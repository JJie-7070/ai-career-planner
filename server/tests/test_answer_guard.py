# -*- coding: utf-8 -*-
"""实时通话回答守卫：规则、模型兜底与降级测试。"""

import pytest

from server.app.services import answer_guard
from server.app.services.answer_guard import guard_answer

ANSWER = "我熟悉 Java 集合与并发，做过订单系统优化，响应时间从 500ms 降到 200ms。"


@pytest.fixture(autouse=True)
def _default_legacy_mode(monkeypatch):
    """默认用例按 legacy 模式运行，避免触发真实 Qwen3 模型加载；模式相关用例自行覆盖。"""
    monkeypatch.setenv("ANSWER_GUARD_MODE", "legacy")
    yield


def test_guard_default_mode_is_qwen3(monkeypatch):
    """未配置 ANSWER_GUARD_MODE 时，主链路默认使用微调后的 Qwen3。"""
    monkeypatch.delenv("ANSWER_GUARD_MODE", raising=False)
    assert answer_guard._guard_mode() == "qwen3"


def test_guard_default_qwen3_mode_calls_model(monkeypatch):
    monkeypatch.delenv("ANSWER_GUARD_MODE", raising=False)
    _patch_qwen(monkeypatch, {"status": "ok", "verdict": "valid", "reason": "属于有效作答", "latency_ms": 500.0})
    result = guard_answer("那你还有时间一个星期。")
    assert result.source == "qwen3"
    assert result.verdict == "valid"


def test_guard_rules_reject_noise_and_keep_valid():
    assert guard_answer("怎么不播了？").verdict == "noise"
    assert guard_answer("怎么说着说着又没声音了？").verdict == "noise"
    assert guard_answer("嗯嗯啊啊").verdict == "noise"
    assert guard_answer("啊啊啊啊啊啊啊啊").verdict == "noise"
    assert guard_answer(ANSWER).verdict == "valid"
    # 合法短回答不被误杀
    assert guard_answer("不会").verdict == "valid"
    assert guard_answer("不知道").verdict == "valid"
    assert guard_answer("我负责索引优化把查询从2秒降到300毫秒").verdict == "valid"


def test_guard_model_handles_borderline_sample():
    result = guard_answer("那你还有时间一个星期。")
    assert result.verdict in ("noise", "uncertain")
    assert result.source == "model"


def test_guard_degrades_to_rules_when_model_missing(monkeypatch):
    monkeypatch.setattr(answer_guard, "MODEL_PATH", answer_guard.Path("not_exists_model.joblib"))
    monkeypatch.setattr(answer_guard, "_model", None)
    monkeypatch.setattr(answer_guard, "_model_failed", False)
    result = guard_answer("那你还有时间一个星期。")
    assert result.verdict == "uncertain"
    assert result.source == "fallback"


def test_guard_rule_keeps_project_answers_with_device_words():
    """含设备/环境词但描述项目排查经历的回答不应被规则误杀。"""
    trap = "做实时语音的时候播报中断过，我把播放改成队列后解决。"
    res = guard_answer(trap)
    assert res.verdict == "valid"
    assert res.source == "rule"
    assert guard_answer("压测时服务卡住了，最后定位是连接池没释放。").verdict == "valid"
    assert guard_answer("录音功能偶尔没声音，原因是采样率前后端不一致。").verdict == "valid"
    # 纯设备抱怨仍判噪声
    assert guard_answer("怎么说着说着又没声音了？").verdict == "noise"
    assert guard_answer("测试测试麦克风").verdict == "noise"
    assert guard_answer("喂喂能听到吗").verdict == "noise"


def test_guard_rule_explicit_short_variants():
    for text in ("这个我不会", "这块我没接触过", "我确实不知道", "这个我答不上来", "没有准备过", "不太了解"):
        res = guard_answer(text)
        assert res.verdict == "valid", text
        assert res.source == "rule", text


def _patch_qwen(monkeypatch, payload: dict):
    from server.app.services import answer_guard_qwen3  # noqa: PLC0415

    monkeypatch.setattr(answer_guard_qwen3, "classify_with_timeout", lambda text, timeout_ms=1500: payload)


def test_guard_shadow_mode_records_qwen_without_changing_decision(monkeypatch):
    monkeypatch.setenv("ANSWER_GUARD_MODE", "shadow")
    _patch_qwen(monkeypatch, {"status": "ok", "verdict": "valid", "reason": "有效作答", "latency_ms": 12.3})
    result = guard_answer("那你还有时间一个星期。")
    # 决策仍由 sklearn 给出
    assert result.source == "model"
    assert result.verdict in ("noise", "uncertain")
    # 影子结果被记录
    assert result.shadow_source == "qwen3"
    assert result.shadow_verdict == "valid"
    assert result.shadow_latency_ms == 12.3


def test_guard_shadow_mode_marks_not_ready(monkeypatch):
    monkeypatch.setenv("ANSWER_GUARD_MODE", "shadow")
    _patch_qwen(monkeypatch, {"status": "not_ready", "verdict": None, "reason": "", "latency_ms": 0.0})
    result = guard_answer("那你还有时间一个星期。")
    assert result.source == "model"
    assert result.shadow_source == "not_ready"
    assert result.shadow_verdict == ""


def test_guard_qwen3_mode_uses_model_result(monkeypatch):
    monkeypatch.setenv("ANSWER_GUARD_MODE", "qwen3")
    _patch_qwen(monkeypatch, {"status": "ok", "verdict": "noise", "reason": "非作答内容", "latency_ms": 88.0})
    result = guard_answer("那你还有时间一个星期。")
    assert result.verdict == "noise"
    assert result.source == "qwen3"
    assert result.latency_ms == 88.0


def test_guard_qwen3_mode_falls_back_to_sklearn_on_timeout(monkeypatch):
    monkeypatch.setenv("ANSWER_GUARD_MODE", "qwen3")
    _patch_qwen(monkeypatch, {"status": "timeout", "verdict": None, "reason": "", "latency_ms": 1500.0})
    result = guard_answer("那你还有时间一个星期。")
    assert result.source == "qwen3_fallback"
    assert result.verdict in ("noise", "uncertain")
    assert "降级sklearn" in result.reason
    assert result.latency_ms == 1500.0


def test_qwen3_parse_output_contract():
    from server.app.services.answer_guard_qwen3 import parse_output  # noqa: PLC0415

    ok = parse_output('{"verdict": "valid", "reason": "属于有效作答"}')
    assert ok is not None and ok.verdict == "valid"
    fenced = parse_output('```json\n{"verdict": "noise", "reason": "非作答内容"}\n```')
    assert fenced is not None and fenced.verdict == "noise"
    assert parse_output("不是 JSON") is None
    assert parse_output('{"verdict": "other", "reason": "x"}') is None
