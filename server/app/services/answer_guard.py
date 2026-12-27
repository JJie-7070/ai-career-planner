# -*- coding: utf-8 -*-
"""实时通话回答文本守卫：规则优先 + 轻量文本分类模型兜底。

目标：拦截明显不是作答的 ASR 转写（纯语气词、重复噪声、设备/环境元话语、过短碎片），
避免其被保存为正式回答；答错/答得浅/跑题仍正常落库，由评估维度扣分。
- 规则层处理确定性噪声与合法短回答（如“不会”走正常作答或跳过）；
- 边界样本交给本地轻量字符 n-gram 文本分类模型（sklearn 训练产物，毫秒级、无网络）；
- 模型缺失或异常时自动降级为规则结果，不阻塞通话；
- 输出结构由 Pydantic 校验，供测试与审计。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

MODEL_PATH = Path(__file__).resolve().parents[1] / "resources" / "answer_guard_model.joblib"

_FILLER_RE = re.compile(r"[嗯啊哦呃额唔哎诶呀吧呢嘛哈]+")
_PUNCT_RE = re.compile(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】<>《》\-—~…·]+")
_META_RE = re.compile(
    r"(怎么不播|没声音|没有声音|听不到|听不见|怎么说着说着|播报中断|怎么停了|卡住了|断网|"
    r"测试测试|喂喂|能听到吗|听得到吗|你还在吗|怎么没反应)"
)
_TECH_RE = re.compile(
    r"(python|java|sql|mysql|redis|fastapi|pydantic|rag|agent|llm|vue|docker|linux|git|"
    r"接口|项目|实现|负责|优化|算法|数据结构|索引|缓存|并发|测试|部署|模型|切片|检索|"
    r"向量|数据库|后端|前端|框架|代码|函数|组件|系统|服务|性能|架构|实习|简历|课程)",
    re.IGNORECASE,
)
# 设备/环境词伴随项目排查、处理经历时属于有效作答（避免误杀“项目里遇到过没声音问题”类回答）
_EXPERIENCE_RE = re.compile(
    r"(项目|实习|负责|处理过|处理|解决|定位|排查|发现|检查|后来|当时|之前|有一次|改成|补了|加了|"
    r"做过|实现|优化|上线|原因是)"
)
_EXPLICIT_SHORT = {
    "不会", "不知道", "不清楚", "没准备", "跳过", "不太会", "不会做", "没思路", "不知道怎么做",
    "不会不会", "没想好", "答不上来",
}
# 显式短回答变体（如“这个我不会”“这块我没接触过”“没有准备过”），长度受限避免误放行长噪声
_EXPLICIT_SHORT_RE = re.compile(
    r"(不会|不知道|不清楚|没准备|没有准备|没思路|答不上来|不太会|不会做|没接触过|没了解过|不太了解|"
    r"没学过|没做过|不熟悉|忘了|没想好|不太懂|不熟|没怎么用过)"
)

_model = None
_model_failed = False


class AnswerGuardResult(BaseModel):
    """回答守卫判定结果（供实时通话与测试使用）。"""

    verdict: Literal["valid", "noise", "uncertain"] = Field(description="有效作答 / 噪声或非作答 / 不确定")
    reason: str = Field(default="", description="判定原因（内部审计，不直接展示给学生）")
    source: Literal["rule", "model", "fallback", "qwen3", "qwen3_fallback"] = Field(
        default="rule", description="判定来源"
    )
    latency_ms: float = Field(default=0.0, description="模型判定耗时（毫秒）")
    shadow_verdict: str = Field(default="", description="影子模式下 Qwen3 判定结果（仅记录不拦截）")
    shadow_source: str = Field(default="", description="影子模式 Qwen3 状态：qwen3/not_ready/timeout/invalid 等")
    shadow_reason: str = Field(default="", description="影子模式 Qwen3 判定原因")
    shadow_latency_ms: float = Field(default=0.0, description="影子模式 Qwen3 耗时（毫秒）")


def _compact(text: str) -> str:
    return _PUNCT_RE.sub("", (text or "").strip())


def _get_model():
    global _model, _model_failed
    if _model is not None:
        return _model
    if _model_failed:
        return None
    try:
        import joblib  # noqa: PLC0415

        if not MODEL_PATH.exists():
            _model_failed = True
            return None
        _model = joblib.load(MODEL_PATH)
        return _model
    except Exception as exc:  # noqa: BLE001 模型不可用不阻塞主链路
        _model_failed = True
        print(f"[answer-guard] 文本分类模型加载失败，降级规则：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def _rule_check(text: str) -> AnswerGuardResult | None:
    """确定性规则：返回结果表示可直接定论；返回 None 表示交给模型判断。"""
    compact = _compact(text)
    stripped = _FILLER_RE.sub("", compact)
    if compact in _EXPLICIT_SHORT or stripped in _EXPLICIT_SHORT:
        return AnswerGuardResult(verdict="valid", reason="显式短回答（不会/跳过类）", source="rule")
    if len(stripped) <= 8 and _EXPLICIT_SHORT_RE.search(stripped):
        return AnswerGuardResult(verdict="valid", reason="显式短回答（不会/不了解类）", source="rule")
    if len(stripped) < 4:
        return AnswerGuardResult(verdict="noise", reason="有效字数过短", source="rule")
    # 单字/单片段高重复（ASR 噪声典型形态）
    if len(stripped) <= 40:
        top = max(stripped.count(ch) for ch in set(stripped)) if stripped else 0
        if top / max(1, len(stripped)) >= 0.55:
            return AnswerGuardResult(verdict="noise", reason="重复噪声", source="rule")
    if _META_RE.search(stripped):
        # 含设备/环境词，但同时具备项目排查经历描述且内容足够长 → 视为有效作答
        if len(stripped) >= 12 and _EXPERIENCE_RE.search(stripped):
            return AnswerGuardResult(verdict="valid", reason="含设备词但为项目/排查经历", source="rule")
        return AnswerGuardResult(verdict="noise", reason="设备/环境元话语", source="rule")
    if len(stripped) >= 6 and _TECH_RE.search(stripped):
        return AnswerGuardResult(verdict="valid", reason="含技术/项目作答内容", source="rule")
    if len(stripped) >= 12:
        return AnswerGuardResult(verdict="valid", reason="有效内容充足", source="rule")
    return None


def _model_check(text: str) -> AnswerGuardResult:
    model = _get_model()
    if model is None:
        return AnswerGuardResult(verdict="uncertain", reason="模型不可用，规则无法定论", source="fallback")
    try:
        proba = model.predict_proba([text])[0]
        classes = list(model.classes_)
        scores = {str(c): float(p) for c, p in zip(classes, proba)}
        noise_p = scores.get("noise", 0.0)
        valid_p = scores.get("valid", 0.0)
        if noise_p >= 0.7:
            return AnswerGuardResult(verdict="noise", reason=f"模型判定噪声({noise_p:.2f})", source="model")
        if valid_p >= 0.55:
            return AnswerGuardResult(verdict="valid", reason=f"模型判定有效({valid_p:.2f})", source="model")
        return AnswerGuardResult(verdict="uncertain", reason=f"模型不确定(noise={noise_p:.2f})", source="model")
    except Exception as exc:  # noqa: BLE001
        print(f"[answer-guard] 文本分类模型推理失败，降级规则：{type(exc).__name__}: {exc}", file=sys.stderr)
        return AnswerGuardResult(verdict="uncertain", reason="模型推理异常", source="fallback")


def _guard_mode() -> str:
    """读取守卫模式：qwen3（默认，规则+Qwen3 边界判定，失败降级 sklearn）/ shadow / legacy。"""
    from server.app.core.config import get_env  # noqa: PLC0415

    mode = get_env("ANSWER_GUARD_MODE", "qwen3").lower()
    return mode if mode in ("legacy", "shadow", "qwen3") else "qwen3"


def _qwen3_timeout_ms() -> int:
    from server.app.core.config import get_int  # noqa: PLC0415

    return max(200, get_int("ANSWER_GUARD_TIMEOUT_MS", 3000))


def _qwen3_classify(text: str, timeout_ms: int) -> tuple[AnswerGuardResult | None, str, float]:
    """调用 Qwen3 边界模型；返回 (结果或 None, 状态, 耗时)。不抛出异常。"""
    from server.app.services import answer_guard_qwen3  # noqa: PLC0415

    try:
        res = answer_guard_qwen3.classify_with_timeout(text, timeout_ms)
    except Exception as exc:  # noqa: BLE001 模型异常不阻塞主链路
        print(f"[answer-guard] Qwen3 调用异常：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None, "error", 0.0
    status = str(res.get("status", "error"))
    latency = float(res.get("latency_ms") or 0.0)
    if status == "ok" and res.get("verdict"):
        result = AnswerGuardResult(
            verdict=res["verdict"],
            reason=f"Qwen3判定：{res.get('reason') or ''}"[:80],
            source="qwen3",
            latency_ms=latency,
        )
        return result, "qwen3", latency
    return None, status, latency


def guard_answer(text: str) -> AnswerGuardResult:
    """判断语音转写是否为有效作答。仅 `noise` 会被实时通话拦截。

    模式（ANSWER_GUARD_MODE，默认 qwen3）：
    - qwen3：规则优先，边界样本走微调后的 Qwen3-0.6B，超时/异常/输出非法/未就绪时降级 sklearn；
    - legacy：规则优先，边界样本走现行 sklearn 模型；
    - shadow：规则优先，边界样本用 sklearn 决策，同时调用 Qwen3 仅记录结果不拦截。
    """
    rule = _rule_check(text)
    if rule is not None:
        return rule
    mode = _guard_mode()
    if mode == "legacy":
        return _model_check(text)
    timeout_ms = _qwen3_timeout_ms()
    if mode == "qwen3":
        qwen_result, status, latency = _qwen3_classify(text, timeout_ms)
        if qwen_result is not None:
            return qwen_result
        base = _model_check(text)
        return base.model_copy(update={
            "source": "qwen3_fallback",
            "reason": f"Qwen3不可用({status})，降级sklearn：{base.reason}"[:120],
            "latency_ms": latency,
        })
    # shadow：sklearn 决策 + Qwen3 影子记录
    base = _model_check(text)
    qwen_result, status, latency = _qwen3_classify(text, timeout_ms)
    update = {"shadow_source": status, "shadow_latency_ms": latency}
    if qwen_result is not None:
        update.update({
            "shadow_verdict": qwen_result.verdict,
            "shadow_reason": qwen_result.reason,
            "shadow_source": "qwen3",
        })
    return base.model_copy(update=update)
