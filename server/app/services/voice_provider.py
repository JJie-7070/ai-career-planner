# -*- coding: utf-8 -*-
"""实时语音 Provider 适配层：流式 ASR（Paraformer）与流式 TTS（CosyVoice）。

设计要点：
- 密钥只存在后端环境变量，音频只在内存流转，不落盘、不写日志；
- 第三方 SDK 为同步回调/线程模型，通过 asyncio.Queue 桥接到事件循环；
- 事件模型统一为 AsrEvent / TtsStream，业务层（interview_realtime）只依赖抽象，
  测试可整体替换 new_asr / new_tts / asr_available / tts_available。
"""

import asyncio
import sys
import threading

from server.app.core.config import get_env, load_dotenv

ASR_SAMPLE_RATE = 16000
TTS_SAMPLE_RATE = 24000
DEFAULT_ASR_MODEL = "paraformer-realtime-v2"
DEFAULT_TTS_MODEL = "cosyvoice-v2"
DEFAULT_TTS_VOICE = "longxiaochun_v2"


class VoiceProviderError(RuntimeError):
    """语音能力不可用或调用失败。"""


class AsrEvent:
    """ASR 事件：kind ∈ partial / final / error / done。"""

    __slots__ = ("kind", "text", "message")

    def __init__(self, kind: str, text: str = "", message: str = ""):
        self.kind = kind
        self.text = text
        self.message = message

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"AsrEvent(kind={self.kind!r}, text={self.text[:20]!r})"


class AsrStream:
    """流式识别抽象：open → push → (事件队列) → finish/cancel。"""

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.queue: asyncio.Queue = asyncio.Queue()

    async def open(self) -> None:
        raise NotImplementedError

    def push(self, pcm16: bytes) -> None:
        raise NotImplementedError

    async def finish(self) -> str:
        raise NotImplementedError

    async def cancel(self) -> None:
        raise NotImplementedError

    def result_text(self) -> str:
        return ""

    async def next_event(self) -> AsrEvent:
        return await self.queue.get()


class DashScopeAsrStream(AsrStream):
    """DashScope Paraformer 实时流式识别适配（16k 单声道 PCM S16LE）。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, model: str | None = None):
        super().__init__(loop)
        self.model = model or get_env("DASHSCOPE_ASR_MODEL", DEFAULT_ASR_MODEL)
        self._rec = None
        self._lock = threading.Lock()
        self._completed: list[str] = []
        self._latest = ""
        self._done_sent = False
        self._error_sent = False
        self._running = False

    def _emit(self, event: AsrEvent) -> None:
        try:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, event)
        except RuntimeError:
            pass  # 事件循环已关闭

    def _display(self) -> str:
        with self._lock:
            return "".join(self._completed)

    def _on_sentence(self, sentence: dict) -> None:
        text = (sentence.get("text") or "").strip()
        if not text:
            return
        ended = sentence.get("end_time") is not None
        with self._lock:
            if ended:
                if not self._completed or self._completed[-1] != text:
                    self._completed.append(text)
                self._latest = text
                display = "".join(self._completed)
            else:
                self._latest = text
                display = "".join(self._completed) + text
        self._emit(AsrEvent("final" if ended else "partial", display))

    async def open(self) -> None:
        load_dotenv()
        api_key = get_env("DASHSCOPE_API_KEY")
        if not api_key:
            raise VoiceProviderError("未配置 DASHSCOPE_API_KEY")
        try:
            from dashscope.audio.asr import Recognition, RecognitionCallback
        except ImportError as exc:  # pragma: no cover - 依赖缺失
            raise VoiceProviderError("dashscope SDK 未安装") from exc

        stream = self

        class _Cb(RecognitionCallback):
            def on_event(self, result) -> None:
                try:
                    sentence = result.get_sentence()
                    if isinstance(sentence, dict):
                        stream._on_sentence(sentence)
                except Exception:  # noqa: BLE001 SDK 回调异常不得逃逸到 SDK 线程
                    pass

            def on_error(self, result) -> None:
                if stream._error_sent:
                    return
                stream._error_sent = True
                # 注意：SDK 的 RecognitionResult.__str__ 依赖 headers，错误对象可能缺该属性，
                # 这里只读 output/status_code，避免回调线程二次抛异常导致识别流静默卡死
                msg = "ASR 服务返回错误"
                try:
                    output = getattr(result, "output", None)
                    if isinstance(output, dict):
                        text = output.get("message") or output
                        msg = str(text)[:200] or msg
                    elif output is not None:
                        msg = str(output)[:200] or msg
                    else:
                        code = getattr(result, "status_code", "")
                        if code:
                            msg = f"ASR 服务返回错误（{code}）"
                except Exception:  # noqa: BLE001
                    pass
                stream._emit(AsrEvent("error", message=msg))

            def on_complete(self) -> None:
                stream._emit_done()

            def on_close(self) -> None:
                stream._emit_done()

        self._rec = Recognition(
            model=self.model,
            callback=_Cb(),
            format="pcm",
            sample_rate=ASR_SAMPLE_RATE,
        )
        await asyncio.to_thread(self._rec.start)
        self._running = True

    def _emit_done(self) -> None:
        with self._lock:
            if self._done_sent:
                return
            self._done_sent = True
        self._emit(AsrEvent("done"))

    def push(self, pcm16: bytes) -> None:
        if not self._running or self._rec is None:
            return
        self._rec.send_audio_frame(pcm16)

    def result_text(self) -> str:
        with self._lock:
            if self._completed:
                return "".join(self._completed).strip()
            return (self._latest or "").strip()

    async def finish(self) -> str:
        if self._rec is None:
            return self.result_text()
        self._running = False
        try:
            await asyncio.to_thread(self._rec.stop)
        except Exception:  # noqa: BLE001 已停止/连接异常时以已收结果为准
            pass
        self._emit_done()
        return self.result_text()

    async def cancel(self) -> None:
        if self._rec is None:
            return
        was_running = self._running
        self._running = False
        if was_running:
            try:
                await asyncio.to_thread(self._rec.stop)
            except Exception:  # noqa: BLE001
                pass
        self._emit_done()


class TtsStream:
    """流式合成抽象：start(text) 后通过 next_item() 读取 ("audio", bytes) / ("error", str) / ("done", None)。"""

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.queue: asyncio.Queue = asyncio.Queue()

    async def warmup(self) -> None:
        """可选预热（建立连接不产生有效音频）；默认实现为空。"""
        return None

    async def start(self, text: str) -> None:
        raise NotImplementedError

    def begin_cancel(self) -> None:
        """同步标记取消（阻止回调继续产出），SDK 级取消由 cancel 异步完成。"""
        return None

    async def cancel(self) -> None:
        raise NotImplementedError

    async def next_item(self):
        return await self.queue.get()


class DashScopeTtsStream(TtsStream):
    """DashScope CosyVoice 流式合成适配（24k 单声道 PCM S16LE）。"""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        model: str | None = None,
        voice: str | None = None,
    ):
        super().__init__(loop)
        self.model = model or get_env("DASHSCOPE_TTS_MODEL", DEFAULT_TTS_MODEL)
        self.voice = voice or get_env("DASHSCOPE_TTS_VOICE", DEFAULT_TTS_VOICE)
        self._synth = None
        self._cancelled = False
        self._done_queued = False
        self._finished = False
        self._lock = threading.Lock()

    def _put(self, item) -> None:
        try:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, item)
        except RuntimeError:
            pass

    def _put_terminal(self, item) -> None:
        with self._lock:
            if item[0] == "done":
                if self._done_queued:
                    return
                self._done_queued = True
        self._put(item)

    def _worker(self, text: str) -> None:
        try:
            self._synth.streaming_call(text)
            self._synth.streaming_complete(complete_timeout_millis=60000)
        except Exception as exc:  # noqa: BLE001 统一转错误事件
            if not self._cancelled:
                self._put(("error", f"{type(exc).__name__}: {str(exc)[:200]}"))
        finally:
            self._finished = True
            self._put_terminal(("done", None))

    def _build_synth(self) -> None:
        try:
            from dashscope.audio.tts_v2 import SpeechSynthesizer
            from dashscope.audio.tts_v2.speech_synthesizer import AudioFormat, ResultCallback
        except ImportError as exc:  # pragma: no cover
            raise VoiceProviderError("dashscope SDK 未安装") from exc

        stream = self

        class _Cb(ResultCallback):
            def on_data(self, data: bytes) -> None:
                if data and not stream._cancelled:
                    stream._put(("audio", bytes(data)))

            def on_error(self, message) -> None:
                if not stream._cancelled:
                    stream._put(("error", str(message)[:200]))

            def on_complete(self) -> None:
                stream._put_terminal(("done", None))

            def on_close(self) -> None:
                stream._put_terminal(("done", None))

        self._synth = SpeechSynthesizer(
            model=self.model,
            voice=self.voice,
            format=AudioFormat.PCM_24000HZ_MONO_16BIT,
            callback=_Cb(),
        )

    @staticmethod
    def _check_key() -> None:
        if not get_env("DASHSCOPE_API_KEY"):
            raise VoiceProviderError("未配置 DASHSCOPE_API_KEY")

    async def warmup(self) -> None:
        """预建连：发送空文本启动合成任务（无音频输出），后续 start(text) 复用同一连接。"""
        self._check_key()
        if self._synth is None:
            self._build_synth()
        try:
            await asyncio.to_thread(self._synth.streaming_call, "")
        except Exception as exc:  # noqa: BLE001
            raise VoiceProviderError(f"语音合成预热失败：{type(exc).__name__}") from exc

    async def start(self, text: str) -> None:
        self._check_key()
        if self._synth is None:
            self._build_synth()
        # 预热阶段若产生过残留事件（错误/完成），启动正式合成前清空
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._finished = False
        self._done_queued = False
        threading.Thread(target=self._worker, args=(text,), daemon=True).start()

    def begin_cancel(self) -> None:
        self._cancelled = True

    async def cancel(self) -> None:
        self.begin_cancel()
        if self._synth is None or self._finished:
            return
        try:
            await asyncio.to_thread(self._synth.streaming_cancel, 2000)
        except Exception:  # noqa: BLE001 已结束/已关闭时忽略
            pass
        self._put_terminal(("done", None))


def _flag_disabled(name: str) -> bool:
    return get_env(name).lower() in ("0", "false", "off", "no")


def asr_available() -> bool:
    load_dotenv()
    return bool(get_env("DASHSCOPE_API_KEY")) and not _flag_disabled("REALTIME_ASR_ENABLED")


def tts_available() -> bool:
    load_dotenv()
    return bool(get_env("DASHSCOPE_API_KEY")) and not _flag_disabled("REALTIME_TTS_ENABLED")


def new_asr(loop: asyncio.AbstractEventLoop) -> AsrStream:
    if not asr_available():
        raise VoiceProviderError("实时语音识别未配置")
    return DashScopeAsrStream(loop)


def new_tts(loop: asyncio.AbstractEventLoop) -> TtsStream:
    if not tts_available():
        raise VoiceProviderError("实时语音合成未配置")
    return DashScopeTtsStream(loop)


def capabilities() -> dict:
    """实时语音能力位（供准备页与连接协商使用）。"""
    asr = asr_available()
    tts = tts_available()
    return {
        "engine": "cascaded",
        "available": asr,
        "asr": asr,
        "tts": tts,
        "partial_asr": asr,
        "streaming_tts": tts,
        "barge_in": True,
        "e2e": False,
    }


def log_provider_error(where: str, exc: Exception) -> None:
    """统一的脱敏异常日志入口（不打印密钥/音频）。"""
    print(f"[realtime-voice] {where}失败：{type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
