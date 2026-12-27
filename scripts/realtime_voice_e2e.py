# -*- coding: utf-8 -*-
"""真实链路端到端验证（不依赖浏览器麦克风）：真实 DashScope 流式 TTS/ASR + 真实 LLM + 后端 WebSocket。

流程：创建会话 → 领票据 → 连 WS 听第一题播报 → 用 TTS 合成一段回答音频按 100ms/帧回灌 →
说完 → 校验实时识别/落库/下一题播报 → 跳过一题 → 挂断评估 → 清理测试会话。
音频只在内存流转，不落盘。
"""

import asyncio
import json
import os
import sys
import threading
import time

import httpx

BASE = "http://127.0.0.1:8000"
STUDENT_ID = 5
JOB_CODE = "CC000018800J40763209002"
ANSWER_TEXT = "我熟悉 Java 集合与并发，做过订单系统优化，把响应时间从五百毫秒降到两百毫秒。"


def synthesize_answer_pcm() -> bytes:
    """用真实 CosyVoice 合成回答语音，得到 24k 单声道 PCM S16LE。"""
    from dashscope.audio.tts_v2 import SpeechSynthesizer
    from dashscope.audio.tts_v2.speech_synthesizer import AudioFormat, ResultCallback

    chunks: list[bytes] = []
    done = threading.Event()

    class _Cb(ResultCallback):
        def on_data(self, data: bytes) -> None:
            chunks.append(bytes(data))

        def on_complete(self) -> None:
            done.set()

        def on_close(self) -> None:
            done.set()

        def on_error(self, message) -> None:
            done.set()

    synth = SpeechSynthesizer(
        model=os.environ.get("DASHSCOPE_TTS_MODEL", "cosyvoice-v2"),
        voice=os.environ.get("DASHSCOPE_TTS_VOICE", "longxiaochun_v2"),
        format=AudioFormat.PCM_24000HZ_MONO_16BIT,
        callback=_Cb(),
    )
    synth.streaming_call(ANSWER_TEXT)
    synth.streaming_complete(complete_timeout_millis=30000)
    done.wait(timeout=5)
    return b"".join(chunks)


def downmix_24k_to_16k(pcm: bytes) -> bytes:
    """24k→16k 线性重采样（整段离线处理，仅用于验证）。"""
    import struct

    samples = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
    ratio = 24000 / 16000
    out = []
    for i in range(int(len(samples) / ratio)):
        pos = i * ratio
        i0 = int(pos)
        i1 = min(len(samples) - 1, i0 + 1)
        frac = pos - i0
        out.append(int(samples[i0] * (1 - frac) + samples[i1] * frac))
    return struct.pack("<%dh" % len(out), *out)


async def wait_event(ws, name: str, *, pred=None, timeout: float = 20.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remain = deadline - loop.time()
        if remain <= 0:
            raise TimeoutError(f"等待事件超时：{name}")
        data = await asyncio.wait_for(ws.recv(), timeout=remain)
        if isinstance(data, bytes):
            continue
        msg = json.loads(data)
        if msg.get("event") == name and (pred is None or pred(msg)):
            return msg


async def recv_until_speaking_done(ws):
    """接收题目 + 音频帧 + audio_end + listening 状态，返回音频字节数与首包延迟。"""
    audio_bytes = 0
    chunks = 0
    first_chunk_at = None
    question_at = None
    audio_end_at = None
    listening_at = None
    question = None
    loop = asyncio.get_running_loop()
    while True:
        data = await asyncio.wait_for(ws.recv(), timeout=30)
        if isinstance(data, bytes):
            chunks += 1
            audio_bytes += len(data)
            if first_chunk_at is None:
                first_chunk_at = loop.time()
            continue
        msg = json.loads(data)
        evt = msg.get("event")
        if evt == "question":
            question = msg
            question_at = loop.time()
        elif evt == "audio_end":
            audio_end_at = loop.time()
            # 新协议：播报合成结束后由前端确认本地播放完成，服务端再切 listening
            await ws.send(json.dumps({"event": "playback_done"}))
        elif evt == "session_state" and msg.get("phase") == "listening":
            listening_at = loop.time()
        elif evt == "error":
            print("  [server error]", msg)
        if audio_end_at and listening_at:
            break
    return question, chunks, audio_bytes, question_at, first_chunk_at, audio_end_at, listening_at


async def main() -> int:
    from server.app.core.llm import load_dotenv

    load_dotenv()
    client = httpx.Client(base_url=BASE, timeout=120)

    print("[1] 创建面试会话…")
    t0 = time.perf_counter()
    r = client.post(
        "/api/interview/sessions",
        json={"student_id": STUDENT_ID, "job_code": JOB_CODE, "mode": "technical", "difficulty": "standard"},
    )
    r.raise_for_status()
    session = r.json()
    sid = session["session_id"]
    print(f"    会话 {sid} 创建耗时 {round((time.perf_counter()-t0)*1000)}ms，首题：{session['current_question']['question'][:40]}...")

    print("[2] 合成回答语音（真实 TTS，仅内存）…")
    pcm16 = downmix_24k_to_16k(synthesize_answer_pcm())
    print(f"    回答音频 {len(pcm16)} 字节 ≈ {round(len(pcm16)/32000, 1)} 秒")

    try:
        r = client.post(
            f"/api/interview/sessions/{sid}/realtime-ticket",
            params={"student_id": STUDENT_ID, "feedback": 1},
        )
        r.raise_for_status()
        ticket = r.json()
        ws_url = BASE.replace("http://", "ws://") + ticket["ws_path"]

        from websockets.asyncio.client import connect

        async with connect(ws_url, max_size=None) as ws:
            print("[3] 已连接，等待第一题播报…")
            q1, chunks, audio_bytes, q_at, first_at, end_at, listen_at = await recv_until_speaking_done(ws)
            print(
                f"    Q{q1['seq']}：{q1['question'][:50]}… | 音频 {chunks} 帧/{audio_bytes} 字节，"
                f"首帧延迟 {round((first_at-q_at)*1000)}ms，播报总耗时 {round((end_at-q_at)*1000)}ms"
            )

            print("[4] 按 100ms/帧回灌回答音频并说完…")
            frame = 3200
            loop = asyncio.get_running_loop()
            for i in range(0, len(pcm16) - frame + 1, frame):
                await ws.send(pcm16[i : i + frame])
                await asyncio.sleep(0.1)
            t_stop = time.perf_counter()
            await ws.send(json.dumps({"event": "speech_end"}))
            final = await wait_event(ws, "asr_final")
            t_final = time.perf_counter()
            saved = await wait_event(ws, "turn_saved")
            t_saved = time.perf_counter()
            q2, chunks2, bytes2, q2_at, first2_at, end2_at, listen2_at = await recv_until_speaking_done(ws)
            print(f"    识别文本：{final['text']}")
            print(
                f"    说完→识别完成 {round((t_final-t_stop)*1000)}ms；识别完成→落库 {round((t_saved-t_final)*1000)}ms；"
                f"落库→下一题首帧音频 {round((first2_at-t_saved)*1000)}ms；总分 {round((first2_at-t_stop)*1000)}ms"
            )
            print(f"    Q{q2['seq']}：{q2['question'][:50]}… | 音频 {chunks2} 帧")

            print("[5] 跳过 Q2…")
            await ws.send(json.dumps({"event": "skip"}))
            saved2 = await wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 2)
            q3, chunks3, *_ = await recv_until_speaking_done(ws)
            print(f"    跳过已保存 skipped={saved2['skipped']}，进入 Q{q3['seq']}")

            print("[6] 挂断并生成评估…")
            t_fin = time.perf_counter()
            await ws.send(json.dumps({"event": "finish"}))
            ev = await wait_event(ws, "evaluation_ready", timeout=60)
            evaluation = ev["session"]["evaluation"]
            print(
                f"    评估完成耗时 {round((time.perf_counter()-t_fin)*1000)}ms，"
                f"综合分 {evaluation['overall_score']}，"
                f"薄弱技能 {evaluation.get('weak_skills')}"
            )
            print(
                "    维度：",
                [(d["dimension"], d["score"], d.get("evidence_valid")) for d in evaluation.get("dimensions", [])],
            )
            print("    告警：", evaluation.get("warnings"))

        detail = client.get(f"/api/interview/sessions/{sid}", params={"student_id": STUDENT_ID}).json()
        apis = [
            (
                t["seq"],
                t.get("answer_source"),
                t.get("skipped"),
                len(t.get("answer_text") or ""),
                bool(t.get("feedback")),
            )
            for t in detail["turns"]
        ]
        print(f"[7] 落库校验：voice_engine={detail.get('voice_engine')} status={detail['status']} turns={apis}")
    finally:
        try:
            client.delete(f"/api/interview/sessions/{sid}", params={"student_id": STUDENT_ID})
            print("[清理] 测试会话已删除")
        except Exception as exc:  # noqa: BLE001
            print(f"[清理] 删除测试会话失败：{exc}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
