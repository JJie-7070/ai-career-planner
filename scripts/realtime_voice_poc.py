# -*- coding: utf-8 -*-
"""M0 PoC：验证 DashScope 流式 TTS / 流式 ASR 与 DeepSeek 流式出题的可行性与延迟。

只读环境变量中的密钥，不打印密钥值；音频仅在内存中流转，不落盘。
运行：python scripts/realtime_voice_poc.py
"""

import json
import os
import threading
import time

from server.app.core.llm import PROVIDERS, load_dotenv

QUESTION_TEXT = "请结合你做过的一个项目，说明你在其中负责的核心模块与难点。"


def _has_keys() -> dict:
    load_dotenv()
    return {
        name: bool(os.environ.get(name, "").strip())
        for name in ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY")
    }


def probe_tts() -> tuple[str, bytes, dict] | None:
    """尝试 DashScope 流式 TTS，返回 (model, pcm_bytes, metrics) 或 None。"""
    from dashscope.audio.tts_v2 import SpeechSynthesizer
    from dashscope.audio.tts_v2.speech_synthesizer import AudioFormat, ResultCallback

    candidates = [
        ("cosyvoice-v2", "longxiaochun_v2"),
        ("qwen-tts", "Cherry"),
        ("cosyvoice-v1", "longxiaochun"),
    ]
    for model, voice in candidates:
        chunks: list[bytes] = []
        state = {"first_ms": None, "error": "", "done": threading.Event()}
        t0 = time.perf_counter()

        class _Cb(ResultCallback):
            def on_data(self, data: bytes) -> None:
                if state["first_ms"] is None:
                    state["first_ms"] = (time.perf_counter() - t0) * 1000
                chunks.append(bytes(data))

            def on_error(self, message) -> None:
                state["error"] = str(message)[:300]

            def on_complete(self) -> None:
                state["done"].set()

            def on_close(self) -> None:
                state["done"].set()

        try:
            synth = SpeechSynthesizer(
                model=model,
                voice=voice,
                format=AudioFormat.PCM_24000HZ_MONO_16BIT,
                callback=_Cb(),
            )
            synth.streaming_call(QUESTION_TEXT)
            synth.streaming_complete(complete_timeout_millis=30000)
            state["done"].wait(timeout=5)
            total_ms = (time.perf_counter() - t0) * 1000
            audio = b"".join(chunks)
            if state["error"] or not audio:
                print(f"[tts] {model}/{voice} 失败: {state['error'] or '无音频返回'}")
                continue
            metrics = {
                "model": model,
                "voice": voice,
                "first_chunk_ms": round(state["first_ms"] or 0),
                "total_ms": round(total_ms),
                "audio_bytes": len(audio),
                "audio_ms": round(len(audio) / 48.0),  # 24kHz*16bit=48000B/s
            }
            print(f"[tts] OK {metrics}")
            return model, audio, metrics
        except Exception as exc:  # noqa: BLE001
            print(f"[tts] {model}/{voice} 异常: {type(exc).__name__}: {str(exc)[:200]}")
            continue
    return None


def probe_asr(pcm: bytes, sample_rate: int = 24000) -> dict:
    """把 TTS 产出的 PCM 以 100ms 帧实时推给流式 Paraformer，测量增量与收尾延迟。"""
    from dashscope.audio.asr import Recognition, RecognitionCallback

    sentences: list[str] = []
    finals: list[str] = []
    state = {"opened": threading.Event(), "error": "", "complete_ms": None}
    partial_times: list[float] = []
    t0 = time.perf_counter()

    class _Cb(RecognitionCallback):
        def on_open(self) -> None:
            state["opened"].set()

        def on_event(self, result) -> None:
            sentence = result.get_sentence()
            if not isinstance(sentence, dict):
                return
            text = (sentence.get("text") or "").strip()
            if not text:
                return
            partial_times.append((time.perf_counter() - t0) * 1000)
            if sentence.get("end_time") is not None:
                finals.append(text)
            if not sentences or sentences[-1] != text:
                sentences.append(text)

        def on_error(self, result) -> None:
            state["error"] = str(getattr(result, "output", result))[:300]

        def on_complete(self) -> None:
            state["complete_ms"] = (time.perf_counter() - t0) * 1000

    rec = Recognition(
        model="paraformer-realtime-v2",
        callback=_Cb(),
        format="pcm",
        sample_rate=sample_rate,
    )
    rec.start()
    if not state["opened"].wait(timeout=10):
        return {"error": "ASR 连接超时未打开"}
    frame_bytes = int(sample_rate * 2 * 0.1)  # 100ms
    sent = 0
    for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
        rec.send_audio_frame(pcm[i : i + frame_bytes])
        sent += 1
        time.sleep(0.1)
    t_stop = time.perf_counter()
    time.sleep(0.2)
    try:
        rec.stop()
    except Exception as exc:  # noqa: BLE001
        state["error"] = state["error"] or f"{type(exc).__name__}: {exc}"
    stop_to_final_ms = (time.perf_counter() - t_stop) * 1000
    metrics = {
        "frames_sent": sent,
        "first_partial_ms": round(partial_times[0]) if partial_times else None,
        "partial_count": len(partial_times),
        "final_text": finals[-1] if finals else "",
        "all_sentences": sentences[-3:],
        "stop_to_done_ms": round(stop_to_final_ms),
        "error": state["error"],
    }
    print(f"[asr] {metrics}")
    return metrics


def probe_llm() -> None:
    """测 DeepSeek 非流式整包与流式首 token 延迟（JSON mode，短出题场景）。"""
    import httpx

    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        print("[llm] 未配置 DEEPSEEK_API_KEY，跳过")
        return
    provider = PROVIDERS[0]
    body = {
        "model": provider["model"],
        "messages": [
            {"role": "system", "content": "你是模拟面试官，只输出 JSON。"},
            {"role": "user", "content": "针对 Java 后端岗位出一道项目题，输出 JSON：{\"question\": str, \"question_type\": str, \"focus\": str, \"is_followup\": bool}"},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.4,
        "max_tokens": 200,
    }
    if provider.get("supports_thinking"):
        body["thinking"] = {"type": "disabled"}

    t0 = time.perf_counter()
    resp = httpx.post(
        provider["url"],
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
        timeout=60,
    )
    resp.raise_for_status()
    non_stream_ms = (time.perf_counter() - t0) * 1000
    content = resp.json()["choices"][0]["message"]["content"]
    print(f"[llm] 非流式 total_ms={round(non_stream_ms)} content={content[:120]}")

    stream_body = dict(body, stream=True, stream_options={"include_usage": True})
    t0 = time.perf_counter()
    first_ms = None
    parts: list[str] = []
    with httpx.stream(
        "POST",
        provider["url"],
        headers={"Authorization": f"Bearer {api_key}"},
        json=stream_body,
        timeout=60,
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            chunk = json.loads(payload)
            choices = chunk.get("choices") or []
            if choices:
                text = (choices[0].get("delta") or {}).get("content")
                if text:
                    if first_ms is None:
                        first_ms = (time.perf_counter() - t0) * 1000
                    parts.append(text)
    total_ms = (time.perf_counter() - t0) * 1000
    print(
        f"[llm] 流式 first_token_ms={round(first_ms or 0)} total_ms={round(total_ms)} "
        f"content_len={len(''.join(parts))}"
    )


def main() -> None:
    print("[env] 密钥存在性:", _has_keys())
    tts = probe_tts() if os.environ.get("DASHSCOPE_API_KEY") else None
    if tts:
        probe_asr(tts[1])
    else:
        print("[tts] 无可用 TTS，跳过 ASR 往返验证")
    probe_llm()


if __name__ == "__main__":
    main()
