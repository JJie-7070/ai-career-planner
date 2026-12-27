# -*- coding: utf-8 -*-
"""实时语音面试编排器（级联流式：流式 ASR + 现有 LLM 出题/反馈/评估 + 流式 TTS）。

确定性原则：
- 轮次上限、追问上限、跳过、评估与证据校验全部复用 interview.py 现有逻辑；
- 单轮状态：listening → thinking(保存/出题) → speaking(播报) → listening；
- 打断（barge-in）只作用于 speaking 阶段：停止播报并回到倾听，不重新出题；
- 单题反馈异步补推，不阻塞下一题播报；
- 音频仅在内存流转（不进数据库、不落盘），仅保存最终转写文本/用时/来源标记；
- 任意外部能力缺失时给出明确错误事件与降级提示，不静默假装成功。
"""

import asyncio
import json
import sys
import time
from contextlib import suppress

from server.app.core.llm import load_dotenv
from server.app.core.redact import redact
from server.app.models.interview import RealtimeClientEvent
from server.app.services import voice_provider
from server.app.services.answer_guard import guard_answer
from server.app.services.interview import (
    CLOSING_LINE,
    MAX_AUDIO_SECONDS,
    InterviewError,
    _generate_feedback,
    _load_feedback_context,
    _require_owned,
    _store_feedback,
    compose_spoken_text,
    ensure_next_question,
    finish_session,
    record_tts_meta,
    save_answer_core,
    session_payload,
    skipped_feedback,
    update_voice_engine,
)

PHASE_LISTENING = "listening"
PHASE_THINKING = "thinking"
PHASE_SPEAKING = "speaking"
PHASE_AWAITING_FINISH = "awaiting_finish"
PHASE_AWAITING_NEXT = "awaiting_next"
PHASE_EVALUATING = "evaluating"
PHASE_FINISHED = "finished"

MAX_FRAME_BYTES = 64 * 1024
MAX_ANSWER_CHARS = 4000
ASR_FINAL_TIMEOUT = 8.0
TTS_IDLE_TIMEOUT = 20.0
TTS_WARMUP_TIMEOUT = 6.0
TTS_WARM_IDLE_MAX = 40.0
PLAYBACK_DONE_TIMEOUT_MIN = 6.0
PLAYBACK_DONE_TIMEOUT_EXTRA = 5.0
PLAYBACK_DONE_TIMEOUT_MAX = 90.0
MAX_TURN_AUDIO_BYTES = int(voice_provider.ASR_SAMPLE_RATE * 2 * (MAX_AUDIO_SECONDS + 1))
# 浏览器正常按 100ms 帧发送（3200 字节）；超过此值视为异常或超时连接
MAX_WS_FRAME_GUARD = 8 * 1024 * 1024


def _log(where: str, exc: Exception) -> None:
    print(f"[realtime] {where}失败：{type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)


class RealtimeCall:
    def __init__(self, ws, session_id: int, student_id: int, *, engine: str = "cascaded", want_feedback: bool = True):
        self.ws = ws
        self.session_id = int(session_id)
        self.student_id = int(student_id)
        self.engine = engine or "cascaded"
        self.want_feedback = bool(want_feedback)

        self.status = "in_progress"
        self.phase = PHASE_LISTENING
        self.answered = 0
        self.total = 6
        self.current_seq: int | None = None
        self.muted = False
        self._closing = False

        self.send_lock = asyncio.Lock()
        self.controls: asyncio.Queue = asyncio.Queue()
        self._closed = False
        self._ws_closed = False
        self._finalizing = False

        self.asr = None
        self.asr_pump_task: asyncio.Task | None = None
        self.turn_timer: asyncio.Task | None = None
        self.speak_task: asyncio.Task | None = None
        self.answer_task: asyncio.Task | None = None
        self.feedback_tasks: set[asyncio.Task] = set()
        self._warmed_tts = None
        self._warm_task: asyncio.Task | None = None
        self._warmed_at = 0.0
        self._playback_event: asyncio.Event | None = None
        self._awaiting_playback = False
        self._bg_tasks: set[asyncio.Task] = set()
        self.listening_started = 0.0
        self.turn_audio_bytes = 0

    # ---------- 发送通道 ----------

    async def _send(self, event: str, **fields) -> None:
        if self._ws_closed:
            return
        payload = {"event": event, **fields}
        try:
            async with self.send_lock:
                await self.ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # noqa: BLE001 连接关闭等统一忽略
            self._ws_closed = True
            with suppress(Exception):
                self.controls.put_nowait(None)

    async def _send_bytes(self, data: bytes) -> None:
        if self._ws_closed or not data:
            return
        try:
            async with self.send_lock:
                await self.ws.send_bytes(data)
        except Exception:  # noqa: BLE001
            self._ws_closed = True
            with suppress(Exception):
                self.controls.put_nowait(None)

    async def _error(self, code: str, message: str, *, recoverable: bool = True, fallback: str = "") -> None:
        await self._send("error", code=code, message=message, recoverable=bool(recoverable), fallback=fallback)

    def _state_payload(self, **extra) -> dict:
        return {
            "status": self.status,
            "phase": self.phase,
            "seq": self.current_seq,
            "answered": self.answered,
            "total": self.total,
            "engine": self.engine,
            "muted": self.muted,
            "closing": self._closing,
            "tts": voice_provider.tts_available(),
            "asr": voice_provider.asr_available(),
            "max_seconds": MAX_AUDIO_SECONDS,
            **extra,
        }

    async def _send_state(self) -> None:
        await self._send("session_state", **self._state_payload())

    # ---------- 主入口 ----------

    async def run(self) -> None:
        load_dotenv()
        try:
            session = await asyncio.to_thread(_require_owned, self.session_id, self.student_id)
        except InterviewError as exc:
            await self._error("session_invalid", str(exc), recoverable=False)
            return
        except Exception as exc:  # noqa: BLE001
            _log("会话校验", exc)
            await self._error("internal_error", "会话校验失败，请稍后重试", recoverable=False)
            return
        if session["status"] == "finished":
            self.status = "finished"
            self.phase = PHASE_FINISHED
            try:
                payload = await asyncio.to_thread(session_payload, self.session_id, self.student_id)
            except Exception:  # noqa: BLE001
                payload = {}
            await self._send_state()
            if payload:
                await self._send("evaluation_ready", session=payload)
            return
        self.session = session
        with suppress(Exception):
            await asyncio.to_thread(update_voice_engine, self.session_id, self.engine)
        recv_task = asyncio.create_task(self._recv_loop())
        try:
            await self._announce_current()
            while not self._closed:
                msg = await self.controls.get()
                if msg is None:
                    break
                await self._dispatch(msg)
        finally:
            await self._shutdown(recv_task)

    async def _recv_loop(self) -> None:
        from fastapi import WebSocketDisconnect

        try:
            while True:
                raw = await self.ws.receive()
                if raw.get("type") == "websocket.disconnect":
                    break
                pcm = raw.get("bytes")
                if pcm is not None:
                    await self._handle_audio(pcm)
                    continue
                text = raw.get("text")
                if text is None:
                    continue
                try:
                    data = json.loads(text)
                    event = RealtimeClientEvent.model_validate(data)
                except Exception:  # noqa: BLE001 非法帧忽略
                    continue
                if event.event == "ping":
                    await self._send("pong")
                    continue
                if event.event == "mute":
                    self.muted = bool(event.muted)
                    continue
                await self.controls.put(event.model_dump())
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                _log("接收循环", exc)
        finally:
            with suppress(Exception):
                self.controls.put_nowait(None)

    # ---------- 会话恢复 / 播报当前题 ----------

    async def _announce_current(self) -> None:
        try:
            payload = await asyncio.to_thread(session_payload, self.session_id, self.student_id)
        except Exception as exc:  # noqa: BLE001
            _log("加载会话", exc)
            await self._error("load_failed", "加载面试会话失败，请返回重试", recoverable=False)
            self._closed = True
            return
        self.answered = int(payload["progress"]["answered"])
        self.total = int(payload.get("max_questions") or 6)
        self.status = payload.get("status") or "in_progress"
        if self.status == "finished":
            self.phase = PHASE_FINISHED
            await self._send_state()
            await self._send("evaluation_ready", session=payload)
            self._closed = True
            return
        q = payload.get("current_question")
        if q:
            self.current_seq = int(q["seq"])
            self.phase = PHASE_SPEAKING
            await self._send_state()
            await self._emit_question(q)
            self._start_speaking(q)
            return
        if self.answered >= self.total:
            self.phase = PHASE_AWAITING_FINISH
            await self._send_state()
            return
        self.phase = PHASE_THINKING
        await self._send_state()
        self.answer_task = asyncio.create_task(self._generate_next_and_announce())

    async def _emit_question(self, q: dict) -> None:
        self.current_seq = int(q.get("seq") or self.current_seq or 0)
        await self._send(
            "question",
            seq=self.current_seq,
            reaction=q.get("reaction") or "",
            question=q.get("question") or "",
            question_type=q.get("question_type") or "",
            focus=q.get("focus") or "",
            is_followup=bool(q.get("is_followup")),
        )

    def _start_speaking(self, q: dict) -> None:
        self.phase = PHASE_SPEAKING
        self.speak_task = asyncio.create_task(self._run_speak(q))

    def _spawn_bg(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    @staticmethod
    def _playback_timeout(sent_bytes: int, text: str, fallback: bool) -> float:
        if fallback or sent_bytes <= 0:
            estimate = max(8.0, len(text or "") * 0.25 + 5.0)
        else:
            estimate = sent_bytes / (voice_provider.TTS_SAMPLE_RATE * 2.0)
        return min(
            PLAYBACK_DONE_TIMEOUT_MAX,
            max(PLAYBACK_DONE_TIMEOUT_MIN, estimate + PLAYBACK_DONE_TIMEOUT_EXTRA),
        )

    async def _stream_tts_once(self, tts, text: str) -> tuple[bool, bool, int]:
        """单次合成并下发音频帧，返回 (是否已发音频, 是否正常结束, 已发送字节数)。"""
        await tts.start(text)
        sent_any = False
        sent_bytes = 0
        normal = False
        while True:
            if self.phase != PHASE_SPEAKING:
                return sent_any, False, sent_bytes
            kind, payload = await asyncio.wait_for(tts.next_item(), timeout=TTS_IDLE_TIMEOUT)
            if kind == "audio":
                if payload:
                    if self.phase != PHASE_SPEAKING:
                        return sent_any, False, sent_bytes
                    await self._send_bytes(payload)
                    sent_any = True
                    sent_bytes += len(payload)
            elif kind == "error":
                raise voice_provider.VoiceProviderError(str(payload))
            else:
                normal = True
                break
        return sent_any, normal, sent_bytes

    async def _run_speak(self, q: dict) -> None:
        self.phase = PHASE_SPEAKING
        await self._send_state()
        seq = int(q.get("seq") or 0)
        text = q.get("question") or ""
        speak_text = compose_spoken_text(q.get("reaction") or "", text)
        tts = None
        sent_any = False
        sent_bytes = 0
        fallback = False
        fallback_reason = ""
        normal = False
        voice_name = ""
        try:
            if not voice_provider.tts_available():
                fallback = True
                fallback_reason = "tts_unavailable"
                await self._error(
                    "tts_unavailable",
                    "实时语音播报未启用，已使用浏览器语音播报",
                    recoverable=True,
                    fallback="browser_tts",
                )
            else:
                loop = asyncio.get_running_loop()
                for attempt in range(2):
                    if self.phase != PHASE_SPEAKING:
                        return
                    try:
                        tts = await self._take_warmed_tts() if attempt == 0 else None
                        if tts is None:
                            tts = voice_provider.new_tts(loop)
                        voice_name = str(getattr(tts, "voice", "") or "")
                        sent_any, normal, sent_bytes = await self._stream_tts_once(tts, speak_text)
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 TTS 失败先重试，再降级浏览器播报
                        _log("TTS 播报", exc)
                        if tts is not None:
                            tts.begin_cancel()
                            self._spawn_bg(tts.cancel())
                            tts = None
                        if sent_any:
                            fallback_reason = "tts_interrupted"
                            await self._error(
                                "tts_failed", "语音播报中断，请阅读题目文字", recoverable=True, fallback=""
                            )
                            break
                        if attempt == 0:
                            print(
                                f"[realtime-tts] 合成失败，改用新连接重试一次：{type(exc).__name__}: {str(exc)[:160]}",
                                file=sys.stderr,
                            )
                            continue
                        fallback = True
                        fallback_reason = "tts_failed"
                        await self._error(
                            "tts_failed",
                            "实时语音播报失败，已使用浏览器语音播报",
                            recoverable=True,
                            fallback="browser_tts",
                        )
                        break
        finally:
            if tts is not None and not normal:
                tts.begin_cancel()
                self._spawn_bg(tts.cancel())
        if self.phase != PHASE_SPEAKING:
            return
        meta = {
            "provider": "browser" if fallback else "dashscope",
            "voice": "browser" if fallback else (voice_name or "unknown"),
            "fallback": bool(fallback),
            "reason": fallback_reason,
            "engine": self.engine,
        }
        if fallback or fallback_reason:
            print(
                f"[realtime-tts] session={self.session_id} seq={seq} provider={meta['provider']} "
                f"voice={meta['voice']} fallback={meta['fallback']} reason={fallback_reason or 'ok'}",
                file=sys.stderr,
            )
        try:
            await asyncio.to_thread(record_tts_meta, self.session_id, seq, meta)
        except Exception as exc:  # noqa: BLE001 记录失败不影响播报
            _log("记录TTS元数据", exc)
        await self._send("audio_end", seq=seq, fallback=fallback, fallback_text=speak_text)
        # 等待前端播完本地队列后再进入倾听，避免缓冲尾段被本地打断或漏收开头语音
        event = asyncio.Event()
        self._playback_event = event
        self._awaiting_playback = True
        timeout = self._playback_timeout(sent_bytes, speak_text, fallback)
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            print(
                f"[realtime] 等待播放完成超时（session={self.session_id} seq={seq} timeout={timeout:.1f}s），强制进入倾听",
                file=sys.stderr,
            )
        finally:
            self._awaiting_playback = False
            if self._playback_event is event:
                self._playback_event = None
        if self.phase != PHASE_SPEAKING:
            return
        if self._closing:
            self._closing = False
            await self._dispose_warm_tts()
            self.phase = PHASE_AWAITING_FINISH
            await self._send_state()
            return
        self.phase = PHASE_LISTENING
        await self._send_state()
        await self._open_asr()

    # ---------- TTS 预热（倾听阶段预建连，降低下一题首帧延迟） ----------

    def _start_tts_warmup(self) -> None:
        if self._warmed_tts is not None or self._warm_task is not None:
            return
        if not voice_provider.tts_available():
            return
        try:
            stream = voice_provider.new_tts(asyncio.get_running_loop())
        except Exception:  # noqa: BLE001 预热失败不影响正常路径
            return
        self._warmed_tts = stream
        self._warmed_at = time.monotonic()
        self._warm_task = asyncio.create_task(self._run_tts_warmup(stream))

    async def _run_tts_warmup(self, stream) -> bool:
        try:
            await asyncio.wait_for(stream.warmup(), timeout=TTS_WARMUP_TIMEOUT)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 预热失败不提示用户，使用时回退新建连接
            voice_provider.log_provider_error("TTS 预热", exc)
            with suppress(Exception):
                await stream.cancel()
            return False

    async def _take_warmed_tts(self):
        stream = self._warmed_tts
        task = self._warm_task
        warmed_at = self._warmed_at
        self._warmed_tts = None
        self._warm_task = None
        self._warmed_at = 0.0
        if stream is None:
            return None
        if warmed_at and (time.monotonic() - warmed_at) > TTS_WARM_IDLE_MAX:
            print(
                f"[realtime-tts] 预热连接空闲 {time.monotonic() - warmed_at:.1f}s 超过上限，丢弃重建",
                file=sys.stderr,
            )
            if task is not None and not task.done():
                task.cancel()
            with suppress(Exception):
                await stream.cancel()
            return None
        ok = False
        if task is not None:
            with suppress(asyncio.CancelledError, Exception):
                if task.done():
                    ok = bool(task.result())
                else:
                    ok = bool(await asyncio.wait_for(task, timeout=TTS_WARMUP_TIMEOUT))
        if not ok:
            with suppress(Exception):
                await stream.cancel()
            return None
        return stream

    async def _dispose_warm_tts(self) -> None:
        stream = self._warmed_tts
        task = self._warm_task
        self._warmed_tts = None
        self._warm_task = None
        self._warmed_at = 0.0
        if task is not None:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        if stream is not None:
            with suppress(Exception):
                await stream.cancel()

    # ---------- 倾听 / ASR ----------

    async def _open_asr(self) -> None:
        await self._close_asr_stream()
        await self._dispose_warm_tts()
        self._finalizing = False
        self._start_tts_warmup()
        if not voice_provider.asr_available():
            await self._error(
                "asr_unavailable", "实时语音识别未启用，请改用文字作答", recoverable=True, fallback="text"
            )
            return
        loop = asyncio.get_running_loop()
        try:
            asr = voice_provider.new_asr(loop)
            await asr.open()
        except Exception as exc:  # noqa: BLE001
            _log("ASR 连接", exc)
            await self._error(
                "asr_unavailable",
                "实时语音识别连接失败，请改用文字作答或稍后重试",
                recoverable=True,
                fallback="text",
            )
            return
        self.asr = asr
        self.turn_audio_bytes = 0
        self.listening_started = time.perf_counter()
        self.asr_pump_task = asyncio.create_task(self._pump_asr(asr))
        self._cancel_turn_timer()
        self.turn_timer = asyncio.create_task(self._turn_guard(self.current_seq))

    async def _pump_asr(self, asr) -> None:
        try:
            while self.asr is asr:
                ev = await asr.next_event()
                if self.asr is not asr:
                    break
                if ev.kind in ("partial", "final"):
                    if self.phase == PHASE_LISTENING:
                        await self._send("asr_partial", text=ev.text)
                elif ev.kind == "error":
                    await self._error(
                        "asr_error", "语音识别出现异常，请重试或改用文字作答", recoverable=True, fallback="text"
                    )
                elif ev.kind == "done":
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log("ASR 事件循环", exc)

    async def _turn_guard(self, seq) -> None:
        try:
            await asyncio.sleep(MAX_AUDIO_SECONDS)
            if self.phase == PHASE_LISTENING and self.current_seq == seq:
                with suppress(Exception):
                    self.controls.put_nowait({"event": "speech_end", "text": "", "muted": False})
        except asyncio.CancelledError:
            pass

    def _cancel_turn_timer(self) -> None:
        task = self.turn_timer
        self.turn_timer = None
        if task is not None and not task.done():
            task.cancel()

    async def _close_asr_stream(self) -> None:
        asr = self.asr
        self.asr = None
        pump = self.asr_pump_task
        self.asr_pump_task = None
        if pump is not None and not pump.done():
            pump.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await pump
        if asr is not None:
            with suppress(Exception):
                await asr.cancel()

    async def _handle_audio(self, pcm: bytes) -> None:
        if self._ws_closed:
            return
        if len(pcm) > MAX_WS_FRAME_GUARD:
            await self._error("audio_frame_too_large", "音频帧过大，已忽略", recoverable=True)
            return
        if self.phase != PHASE_LISTENING or self.muted or self.asr is None or self._finalizing:
            return
        if not pcm:
            return
        if len(pcm) > MAX_FRAME_BYTES:
            await self._error("audio_frame_too_large", "音频帧过大，请降低发送频率", recoverable=True)
            return
        self.turn_audio_bytes += len(pcm)
        if self.turn_audio_bytes > MAX_TURN_AUDIO_BYTES:
            await self._error(
                "turn_too_long",
                f"单题作答应控制在 {MAX_AUDIO_SECONDS} 秒内，已自动提交本题",
                recoverable=True,
            )
            with suppress(Exception):
                self.controls.put_nowait({"event": "speech_end", "text": "", "muted": False})
            return
        try:
            self.asr.push(pcm)
        except Exception as exc:  # noqa: BLE001
            _log("ASR 送帧", exc)
            await self._error(
                "asr_push_failed", "语音识别连接异常，请改用文字作答", recoverable=True, fallback="text"
            )

    # ---------- 控制事件 ----------

    async def _dispatch(self, msg: dict) -> None:
        evt = str(msg.get("event") or "")
        if evt == "speech_start":
            if self.phase == PHASE_SPEAKING:
                await self._handle_interrupt()
        elif evt == "interrupt":
            await self._handle_interrupt()
        elif evt == "playback_done":
            await self._handle_playback_done()
        elif evt == "speech_end":
            await self._handle_speech_end()
        elif evt == "skip":
            await self._handle_skip()
        elif evt == "text_submit":
            await self._handle_text_submit(str(msg.get("text") or ""))
        elif evt == "next":
            await self._handle_next()
        elif evt == "finish":
            await self._handle_finish()
        elif evt == "start":
            pass
        # 未知事件忽略（向前兼容）

    async def _handle_playback_done(self) -> None:
        if self.phase == PHASE_SPEAKING and self._awaiting_playback and self._playback_event is not None:
            self._playback_event.set()

    async def _handle_interrupt(self) -> None:
        if self.phase != PHASE_SPEAKING:
            return
        if self._closing:
            self.phase = PHASE_AWAITING_FINISH
            self._closing = False
            self._awaiting_playback = False
            if self._playback_event is not None:
                self._playback_event.set()
                self._playback_event = None
            await self._cancel_speaking()
            await self._send_state()
            return
        self.phase = PHASE_LISTENING
        self._awaiting_playback = False
        if self._playback_event is not None:
            self._playback_event.set()
            self._playback_event = None
        await self._cancel_speaking()
        await self._send_state()
        await self._open_asr()

    async def _cancel_speaking(self) -> None:
        task = self.speak_task
        self.speak_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=0.5)

    async def _handle_speech_end(self) -> None:
        if self.phase != PHASE_LISTENING or self._finalizing:
            return
        if self.asr is None:
            return
        self._finalizing = True
        self.phase = PHASE_THINKING
        self._cancel_turn_timer()
        await self._send_state()
        asr = self.asr
        self.asr = None
        pump = self.asr_pump_task
        self.asr_pump_task = None
        duration_s = min(round(time.perf_counter() - self.listening_started, 1), float(MAX_AUDIO_SECONDS))
        text = ""
        try:
            text = await asyncio.wait_for(asr.finish(), timeout=ASR_FINAL_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 超时/异常时以已收结果为准
            _log("ASR 收尾", exc)
            text = asr.result_text()
        if pump is not None and not pump.done():
            pump.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await pump
        with suppress(Exception):
            await asr.cancel()
        duration_ms = int(duration_s * 1000)
        text = (text or "").strip()[:MAX_ANSWER_CHARS]
        self._finalizing = False
        if not text:
            await self._send("asr_final", text="", duration_ms=duration_ms)
            await self._error("asr_empty", "没有识别到有效语音，请重试或改用文字作答", recoverable=True)
            self.phase = PHASE_LISTENING
            await self._send_state()
            await self._open_asr()
            return
        guard = await asyncio.to_thread(guard_answer, text)
        if guard.verdict != "valid":
            print(
                f"[answer-guard] 拦截无效转写：verdict={guard.verdict} source={guard.source} reason={guard.reason}",
                file=sys.stderr,
            )
            await self._send("asr_final", text="", duration_ms=duration_ms)
            await self._error(
                "asr_unusable", "没有识别到有效回答，请重新作答或改用文字", recoverable=True, fallback="text"
            )
            self.phase = PHASE_LISTENING
            await self._send_state()
            await self._open_asr()
            return
        await self._send("asr_final", text=text, duration_ms=duration_ms)
        self.answer_task = asyncio.create_task(
            self._run_answer_pipeline(text, duration_s, False, "voice", guard_meta=guard.model_dump())
        )

    async def _handle_skip(self) -> None:
        if self._closing:
            await self._error("invalid_state", "面试正在结束，请稍候", recoverable=True)
            return
        if self.phase not in (PHASE_LISTENING, PHASE_SPEAKING):
            await self._error("invalid_state", "当前状态不能跳过本题", recoverable=True)
            return
        was_speaking = self.phase == PHASE_SPEAKING
        self.phase = PHASE_THINKING
        self._cancel_turn_timer()
        if was_speaking:
            await self._cancel_speaking()
        await self._close_asr_stream()
        await self._send_state()
        self.answer_task = asyncio.create_task(self._run_answer_pipeline("", 0.0, True, "voice"))

    async def _handle_text_submit(self, raw_text: str) -> None:
        text = raw_text.strip()[:MAX_ANSWER_CHARS]
        if not text:
            await self._error("empty_answer", "回答不能为空", recoverable=True)
            return
        if self._closing:
            await self._error("invalid_state", "面试正在结束，请稍候", recoverable=True)
            return
        if self.phase not in (PHASE_LISTENING, PHASE_SPEAKING):
            await self._error("invalid_state", "当前状态不能提交回答，请稍候再试", recoverable=True)
            return
        was_speaking = self.phase == PHASE_SPEAKING
        self.phase = PHASE_THINKING
        self._cancel_turn_timer()
        if was_speaking:
            await self._cancel_speaking()
        await self._close_asr_stream()
        await self._send_state()
        await self._send("asr_final", text=text, duration_ms=0)
        self.answer_task = asyncio.create_task(self._run_answer_pipeline(text, 0.0, False, "text"))

    async def _handle_next(self) -> None:
        if self.phase != PHASE_AWAITING_NEXT:
            await self._error("invalid_state", "当前不需要生成下一题", recoverable=True)
            return
        self.phase = PHASE_THINKING
        await self._send_state()
        self.answer_task = asyncio.create_task(self._generate_next_and_announce())

    async def _handle_finish(self) -> None:
        if self.phase in (PHASE_EVALUATING, PHASE_FINISHED):
            return
        if self.answered < 1:
            await self._error("invalid_state", "至少完成 1 题后才能生成评估", recoverable=True)
            return
        if self.answer_task is not None and not self.answer_task.done():
            await self._error("busy", "正在保存回答或准备下一题，请稍候再结束", recoverable=True)
            return
        if self._closing:
            self._closing = False
            self.phase = PHASE_AWAITING_FINISH
        prev_phase = self.phase
        self.phase = PHASE_EVALUATING
        self._cancel_turn_timer()
        await self._cancel_speaking()
        await self._close_asr_stream()
        await self._dispose_warm_tts()
        await self._send_state()
        try:
            payload = await asyncio.to_thread(finish_session, self.session_id, self.student_id)
        except Exception as exc:  # noqa: BLE001
            _log("评估生成", exc)
            self.phase = prev_phase
            await self._error("evaluation_failed", "评估生成失败，请重试", recoverable=True, fallback="retry_finish")
            await self._send_state()
            if prev_phase == PHASE_LISTENING:
                await self._open_asr()
            return
        self.status = "finished"
        self.phase = PHASE_FINISHED
        self.answered = int(payload["progress"]["answered"])
        self.total = int(payload.get("max_questions") or self.total)
        self.current_seq = None
        await self._send_state()
        await self._send("evaluation_ready", session=payload)
        self._closed = True
        with suppress(Exception):
            self.controls.put_nowait(None)

    # ---------- 回答落库 / 下一题 / 反馈 ----------

    async def _start_closing(self) -> None:
        """答满全部题目后播报一句固定收尾，播放完成再进入 awaiting_finish。"""
        self._closing = True
        self._cancel_turn_timer()
        await self._close_asr_stream()
        await self._send("closing", text=CLOSING_LINE)
        self._start_speaking({"seq": 0, "reaction": "", "question": CLOSING_LINE})

    async def _run_answer_pipeline(
        self, text: str, duration_s: float, skipped: bool, source: str, guard_meta: dict | None = None
    ) -> None:
        self.phase = PHASE_THINKING
        meta = {"engine": self.engine}
        if guard_meta:
            meta["guard"] = guard_meta
        try:
            saved = await asyncio.to_thread(
                save_answer_core,
                self.session_id,
                self.student_id,
                text,
                duration_s,
                skipped,
                self.current_seq,
                source,
                meta,
            )
        except InterviewError as exc:
            await self._error("answer_failed", redact(exc), recoverable=True)
            await self._resume_listening()
            return
        except Exception as exc:  # noqa: BLE001
            _log("保存回答", exc)
            await self._error("answer_failed", "保存回答失败，请重试", recoverable=True)
            await self._resume_listening()
            return
        turn = saved["turn"]
        answered = int(saved["answered_before"]) + 1
        total = int(saved["max_questions"])
        seq = int(turn["seq"])
        self.answered = answered
        self.total = total
        await self._send(
            "turn_saved",
            seq=seq,
            skipped=bool(skipped),
            duration_s=round(float(duration_s or 0), 1),
            answered=answered,
            total=total,
        )
        if self.want_feedback:
            task = asyncio.create_task(self._run_feedback(saved["session"], turn, text, skipped))
            self.feedback_tasks.add(task)
            task.add_done_callback(self.feedback_tasks.discard)
        if answered >= total:
            await self._start_closing()
            return
        await self._generate_next_and_announce()

    async def _generate_next_and_announce(self) -> None:
        try:
            payload = await asyncio.to_thread(ensure_next_question, self.session_id, self.student_id)
        except Exception as exc:  # noqa: BLE001
            _log("生成下一题", exc)
            await self._error(
                "next_question_failed",
                "回答已保存，但下一题生成失败，可点击重试",
                recoverable=True,
                fallback="retry_next",
            )
            self.phase = PHASE_AWAITING_NEXT
            await self._send_state()
            return
        self.answered = int(payload["progress"]["answered"])
        self.total = int(payload.get("max_questions") or self.total)
        q = payload.get("current_question")
        if not q:
            if self.answered >= self.total:
                await self._dispose_warm_tts()
                self.phase = PHASE_AWAITING_FINISH
                await self._send_state()
                return
            await self._error(
                "next_question_failed",
                "下一题暂未生成，可点击重试",
                recoverable=True,
                fallback="retry_next",
            )
            self.phase = PHASE_AWAITING_NEXT
            await self._send_state()
            return
        await self._emit_question(q)
        self._start_speaking(q)

    async def _run_feedback(self, session: dict, turn: dict, answer: str, skipped: bool) -> None:
        try:
            if skipped:
                fb = skipped_feedback()
            else:
                ctx = await asyncio.to_thread(
                    _load_feedback_context, session, self.student_id
                )
                if ctx is None:
                    return
                fb = await asyncio.to_thread(
                    _generate_feedback,
                    ctx,
                    session.get("mode") or "technical",
                    turn.get("question") or "",
                    turn.get("focus") or "",
                    answer,
                    False,
                )
            if fb is None:
                return
            await asyncio.to_thread(_store_feedback, turn["id"], fb)
            await self._send("feedback", seq=int(turn["seq"]), feedback=fb.model_dump())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 反馈失败不影响主链路
            _log("单题反馈", exc)

    async def _resume_listening(self) -> None:
        self.phase = PHASE_LISTENING
        await self._send_state()
        await self._open_asr()

    # ---------- 收尾 ----------

    async def _shutdown(self, recv_task: asyncio.Task) -> None:
        self._closed = True
        self._cancel_turn_timer()
        tasks = [self.speak_task, self.answer_task, self.asr_pump_task, recv_task, self._warm_task]
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
        if self.asr is not None:
            asr = self.asr
            self.asr = None
            with suppress(Exception):
                await asr.cancel()
        if self._warmed_tts is not None:
            warm = self._warmed_tts
            self._warmed_tts = None
            self._warm_task = None
            with suppress(Exception):
                await warm.cancel()
        for task in tasks:
            if task is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await task
        for task in list(self.feedback_tasks):
            if not task.done():
                task.cancel()
        for task in list(self.feedback_tasks):
            with suppress(asyncio.CancelledError, Exception):
                await task
        self.feedback_tasks.clear()
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        for task in list(self._bg_tasks):
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._bg_tasks.clear()
        with suppress(Exception):
            await self.ws.close()
