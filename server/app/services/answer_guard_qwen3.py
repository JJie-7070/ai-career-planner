# -*- coding: utf-8 -*-
"""回答守卫 Qwen3-0.6B 边界判定模型封装（训练/评估/后续接入共用）。

定位：仅处理规则层无法定论的边界转写文本，输出固定 JSON：
    {"verdict": "valid|noise|uncertain", "reason": "不超过20字的原因"}
默认不参与实时通话主链路（M3 评估通过后再以影子模式接入）。
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MODEL_DIR = ROOT / "models" / "Qwen3-0.6B"
DEFAULT_ADAPTER_DIR = ROOT / "outputs" / "answer_guard_qwen3_lora"

SYSTEM_PROMPT = (
    "你是实时语音面试的回答守卫分类器。判断用户语音转写的文本是否属于有效作答。\n"
    "分类标准：\n"
    "- valid：确实在回答面试问题，包括答错、答得浅、跑题、带口头禅，以及“不会/不知道/跳过”等显式短回答；"
    "如果句子里提到“没声音/听不到/卡住/断网”等词，但实际在讲项目或技术经历，也属于 valid；\n"
    "- noise：明显不是作答，如纯语气词、重复噪声、ASR 乱码、抱怨设备或环境、与面试无关的背景闲聊碎片；\n"
    "- uncertain：内容太短且语义中性，无法判断是否在作答。\n"
    "只输出一个 JSON 对象，不要输出解释或其他文字。格式："
    '{"verdict": "valid|noise|uncertain", "reason": "不超过20字的原因"}'
)

REASON_BY_LABEL = {
    "valid": "属于有效作答",
    "noise": "非作答内容",
    "uncertain": "无法判断是否作答",
}

Verdict = Literal["valid", "noise", "uncertain"]


class AnswerGuardQwenOutput(BaseModel):
    """Qwen3 回答守卫的结构化输出（Pydantic 校验）。"""

    verdict: Verdict = Field(description="有效作答 / 噪声或非作答 / 不确定")
    reason: str = Field(default="", max_length=60, description="简短原因（内部审计）")


def build_messages(text: str) -> list[dict]:
    """构造与训练一致的对话消息（system + user）。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"转写文本：{text}"},
    ]


def build_prompt(tokenizer, text: str) -> str:
    """生成关闭 thinking 的对话提示文本。"""
    messages = build_messages(text)
    try:
        return tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
    except TypeError:
        return tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)


def assistant_target(label: str, reason: str | None = None) -> str:
    """构造训练目标 JSON 字符串。"""
    payload = {"verdict": label, "reason": reason or REASON_BY_LABEL[label]}
    return json.dumps(payload, ensure_ascii=False)


_JSON_RE = re.compile(r"\{[\s\S]*?\}")


def parse_output(raw: str) -> AnswerGuardQwenOutput | None:
    """解析模型输出；容忍 ```json 包裹与前后空白，非法输出返回 None。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    match = _JSON_RE.search(text)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        return AnswerGuardQwenOutput.model_validate(data)
    except Exception:  # noqa: BLE001
        return None


class Qwen3AnswerGuard:
    """本地 Qwen3-0.6B（可选 LoRA adapter）推理封装（懒加载由调用方控制）。"""

    def __init__(
        self,
        model_dir: str | Path = DEFAULT_MODEL_DIR,
        adapter_dir: str | Path | None = DEFAULT_ADAPTER_DIR,
        device: str = "cuda",
        max_new_tokens: int = 24,
        merge_adapter: bool = True,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.adapter_dir = Path(adapter_dir) if adapter_dir else None
        self.device = device
        self.max_new_tokens = max_new_tokens
        self.merge_adapter = merge_adapter
        self._tokenizer = None
        self._model = None
        self._infer_lock = threading.Lock()
        self._loading = False
        self._failed = False

    @property
    def is_ready(self) -> bool:
        return self._model is not None and self._tokenizer is not None

    @property
    def is_failed(self) -> bool:
        return self._failed

    def load(self) -> None:
        if self._loading or self.is_ready or self._failed:
            return
        self._loading = True
        try:
            import torch  # noqa: PLC0415
            from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

            self._tokenizer = AutoTokenizer.from_pretrained(str(self.model_dir))
            dtype = torch.bfloat16 if self.device == "cuda" else torch.float32
            model = AutoModelForCausalLM.from_pretrained(str(self.model_dir), dtype=dtype)
            if self.adapter_dir and self.adapter_dir.exists():
                from peft import PeftModel  # noqa: PLC0415

                model = PeftModel.from_pretrained(model, str(self.adapter_dir))
                if self.merge_adapter:
                    model = model.merge_and_unload()
            model.to(self.device)
            model.eval()
            self._model = model
        except Exception as exc:  # noqa: BLE001 模型不可用不阻塞主链路
            self._failed = True
            print(f"[answer-guard] Qwen3 模型加载失败，将降级：{type(exc).__name__}: {exc}", file=sys.stderr)
        finally:
            self._loading = False

    def ensure_loaded_async(self) -> None:
        """后台线程预加载模型，避免首次边界样本调用阻塞通话。"""
        if self.is_ready or self._loading or self._failed:
            return
        threading.Thread(target=self.load, name="answer-guard-qwen3-load", daemon=True).start()

    def classify(self, text: str) -> dict:
        """返回 verdict/reason/latency_ms/raw；解析失败时 verdict 为 None。"""
        import torch  # noqa: PLC0415

        if not self.is_ready:
            self.load()
        if not self.is_ready:
            raise RuntimeError("Qwen3 模型未就绪")
        with self._infer_lock:
            prompt = build_prompt(self._tokenizer, text)
            inputs = self._tokenizer(prompt, return_tensors="pt").to(self.device)
            started = time.perf_counter()
            with torch.no_grad():
                out = self._model.generate(
                    **inputs,
                    max_new_tokens=self.max_new_tokens,
                    do_sample=False,
                    pad_token_id=self._tokenizer.eos_token_id,
                )
            latency_ms = (time.perf_counter() - started) * 1000
            gen = out[0][inputs["input_ids"].shape[1]:]
            raw = self._tokenizer.decode(gen, skip_special_tokens=True).strip()
        parsed = parse_output(raw)
        return {
            "verdict": parsed.verdict if parsed else None,
            "reason": parsed.reason if parsed else "",
            "latency_ms": round(latency_ms, 1),
            "raw": raw.replace("\n", " ")[:200],
        }


# ---------- 进程级单例与超时封装（供 answer_guard 调用） ----------

_guard: Qwen3AnswerGuard | None = None
_guard_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _build_guard() -> Qwen3AnswerGuard | None:
    """按配置构造单例并后台预加载；配置异常/模型目录缺失时返回 None。"""
    from server.app.core.config import get_env  # noqa: PLC0415

    model_dir = Path(get_env("ANSWER_GUARD_MODEL_DIR", str(DEFAULT_MODEL_DIR)))
    adapter_env = get_env("ANSWER_GUARD_ADAPTER_DIR", str(DEFAULT_ADAPTER_DIR))
    adapter_dir = Path(adapter_env) if adapter_env else None
    if not model_dir.exists():
        print(f"[answer-guard] Qwen3 模型目录不存在：{model_dir}", file=sys.stderr)
        return None
    device = get_env("ANSWER_GUARD_DEVICE", "")
    if not device:
        try:
            import torch  # noqa: PLC0415

            device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:  # noqa: BLE001
            device = "cpu"
    guard = Qwen3AnswerGuard(model_dir=model_dir, adapter_dir=adapter_dir, device=device)
    guard.ensure_loaded_async()
    return guard


def get_guard() -> Qwen3AnswerGuard | None:
    """获取进程级单例（首次调用触发后台预加载，不阻塞）。"""
    global _guard
    if _guard is not None:
        return _guard
    with _guard_lock:
        if _guard is None:
            _guard = _build_guard()
        return _guard


def warmup() -> None:
    """后端启动时调用：后台预加载 Qwen3 守卫模型（不阻塞启动）。"""
    get_guard()


def reset_for_tests() -> None:
    """测试用：清空单例与线程池。"""
    global _guard, _executor
    with _guard_lock:
        _guard = None
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=False)
        _executor = None


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="answer-guard-qwen3")
        return _executor


def classify_with_timeout(text: str, timeout_ms: int = 3000) -> dict:
    """带超时的分类入口，返回 {"status": ok|not_ready|timeout|unavailable|error, ...}。"""
    guard = get_guard()
    if guard is None:
        return {"status": "unavailable", "verdict": None, "reason": "", "latency_ms": 0.0, "raw": ""}
    if guard.is_failed:
        return {"status": "unavailable", "verdict": None, "reason": "", "latency_ms": 0.0, "raw": ""}
    if not guard.is_ready:
        return {"status": "not_ready", "verdict": None, "reason": "", "latency_ms": 0.0, "raw": ""}
    started = time.perf_counter()
    future = _get_executor().submit(guard.classify, text)
    try:
        res = future.result(timeout=max(0.05, timeout_ms / 1000))
    except FutureTimeout:
        return {
            "status": "timeout",
            "verdict": None,
            "reason": "",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "raw": "",
        }
    except Exception as exc:  # noqa: BLE001 推理异常不阻塞主链路
        print(f"[answer-guard] Qwen3 推理异常：{type(exc).__name__}: {exc}", file=sys.stderr)
        return {
            "status": "error",
            "verdict": None,
            "reason": "",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "raw": "",
        }
    res["status"] = "ok" if res.get("verdict") else "invalid"
    return res
