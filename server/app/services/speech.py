# -*- coding: utf-8 -*-
"""语音能力服务适配层（阶段 D）：ASR 用 DashScope Paraformer，不保存音频。

SpeechProvider 抽象屏蔽具体实现：首期 DashScopeParaformerProvider 通过官方 SDK
`Client.audio.asr.recognize_file` 识别本地 WAV；只返回文本，临时音频在用后即删。
TTS 由浏览器 speechSynthesis 承担（不经过服务端）。
"""

import wave
from pathlib import Path

from server.app.core.config import get_env


class SpeechError(RuntimeError):
    """语音识别失败（可直接提示用户重试或改用文本输入）。"""


class SpeechProvider:
    """语音能力接口（未来可替换为其他 ASR 实现）。"""

    def transcribe(self, audio_path: str, sample_rate: int = 16000) -> str:
        raise NotImplementedError


class DashScopeParaformerProvider(SpeechProvider):
    """DashScope Paraformer（paraformer-realtime-v2）本地文件识别适配器。

    科技名词热词表：DashScope SDK 支持通过 vocabulary_id 指定控制台配置的热词表，
    配置环境变量 DASHSCOPE_ASR_VOCABULARY_ID 后自动传入；未配置时使用默认模型行为。
    """

    def __init__(self, model: str | None = None):
        self.model = model or get_env("DASHSCOPE_ASR_MODEL", "paraformer-realtime-v2")

    def transcribe(self, audio_path: str, sample_rate: int = 16000) -> str:
        api_key = get_env("DASHSCOPE_API_KEY")
        if not api_key:
            raise SpeechError("未配置 DASHSCOPE_API_KEY，无法使用语音识别，请改用文本输入")
        try:
            from dashscope import Client
        except ImportError as exc:  # pragma: no cover - 依赖缺失时明确报错
            raise SpeechError("dashscope SDK 未安装，无法使用语音识别，请改用文本输入") from exc
        sentences: dict[int, str] = {}
        vocab_id = get_env("DASHSCOPE_ASR_VOCABULARY_ID")
        try:
            client = Client(api_key=api_key)
            kwargs = {
                "model": self.model,
                "format": "wav",
                "sample_rate": int(sample_rate),
            }
            if vocab_id:
                kwargs["vocabulary_id"] = vocab_id
            events = client.audio.asr.recognize_file(str(audio_path), **kwargs)
            for event in events:
                header = event.get("header") or {}
                evt = header.get("event")
                if evt == "task-failed":
                    msg = (event.get("payload") or {}).get("message") or "语音识别任务失败"
                    raise SpeechError(str(msg))
                if evt != "result-generated":
                    continue
                sentence = ((event.get("payload") or {}).get("output") or {}).get("sentence") or {}
                sid = sentence.get("sentence_id")
                text = (sentence.get("text") or "").strip()
                if sid is not None and text:
                    sentences[int(sid)] = text
        except SpeechError:
            raise
        except Exception as exc:  # noqa: BLE001 SDK/网络异常统一转为可提示错误
            raise SpeechError(f"语音识别失败（{type(exc).__name__}），请重试或改用文本输入") from exc
        result = "".join(sentences[k] for k in sorted(sentences)).strip()
        if not result:
            raise SpeechError("未识别到有效语音内容，请靠近麦克风重试或改用文本输入")
        return result


_provider: SpeechProvider | None = None


def get_speech_provider() -> SpeechProvider:
    global _provider
    if _provider is None:
        _provider = DashScopeParaformerProvider()
    return _provider


def _wav_sample_rate(audio_path: str) -> int:
    """读取 WAV 头获取采样率（前端默认输出 16k 单声道）。"""
    try:
        with wave.open(str(audio_path), "rb") as wf:
            if wf.getnchannels() != 1:
                raise SpeechError("仅支持单声道 WAV 录音")
            return int(wf.getframerate() or 16000)
    except SpeechError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SpeechError("录音文件格式无法解析（仅支持 WAV）") from exc


def transcribe_audio_file(audio_path: str | Path) -> str:
    """对临时 WAV 文件做识别并返回文本（调用方负责删除临时文件）。"""
    path = str(audio_path)
    sample_rate = _wav_sample_rate(path)
    return get_speech_provider().transcribe(path, sample_rate=sample_rate)
