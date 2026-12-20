# -*- coding: utf-8 -*-
"""P2-4 回归：LLM 调用埋点与只读统计接口。"""

from pydantic import BaseModel

from server.app.core.db import db_conn, ensure_llm_calls_table
from server.app.services.observability import llm_usage_summary


class _Out(BaseModel):
    ok: bool


def _insert_row(kind, provider, model, **kw):
    cols = ["kind", "provider", "model", "fallback", "cached", "ok", "latency_s",
            "prompt_tokens", "completion_tokens", "cost", "error"]
    vals = [kind, provider, model, kw.get("fallback", 0), kw.get("cached", 0), kw.get("ok", 1),
            kw.get("latency_s", 0.5), kw.get("prompt_tokens", 0), kw.get("completion_tokens", 0),
            kw.get("cost", 0.0), kw.get("error", "")]
    if kw.get("created_at"):
        cols.append("created_at")
        vals.append(kw["created_at"])
    with db_conn() as conn:
        ensure_llm_calls_table(conn)
        conn.execute(
            f"INSERT INTO llm_calls ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals
        )


def test_summary_aggregation_and_window():
    _insert_row("chat_json", "deepseek", "deepseek-flash", latency_s=1.0, prompt_tokens=10,
                completion_tokens=5, cost=0.001)
    _insert_row("chat_with_tools", "dashscope", "qwen-plus", fallback=1, latency_s=2.0, cost=0.002)
    _insert_row("chat_json", "cache", "deepseek-flash", cached=1, ok=0)
    # 10 天前的记录不应计入默认 7 天窗口
    _insert_row("chat_json", "deepseek", "deepseek-flash", created_at="2000-01-01 00:00:00")

    data = llm_usage_summary(days=7)
    totals = data["totals"]
    assert totals["calls"] == 3
    assert totals["fallbacks"] == 1 and totals["cache_hits"] == 1
    assert totals["prompt_tokens"] == 10 and totals["completion_tokens"] == 5
    assert abs(totals["cost"] - 0.003) < 1e-6
    assert totals["success_rate"] == round(2 / 3, 4)
    assert data["by_provider"][0]["calls"] >= 1
    assert {k["kind"] for k in data["by_kind"]} == {"chat_json", "chat_with_tools"}
    # recent 明细与汇总口径一致：窗口外的历史记录不出现
    assert len(data["recent"]) == 3
    assert all(r["created_at"] != "2000-01-01 00:00:00" for r in data["recent"])


def test_disabled_local_distill_excluded_from_success_rate():
    """本地蒸馏未启用属配置关闭，不计入可用性成功率分母，但单独计数。"""
    _insert_row("chat_json", "deepseek", "deepseek-flash", ok=1)
    _insert_row("local_distill", "local-distill", "Qwen2.5-1.5B-Instruct-LoRA",
                ok=0, error="ENABLE_LOCAL_DISTILL 未启用")

    totals = llm_usage_summary(days=7)["totals"]
    assert totals["calls"] == 2 and totals["ok_calls"] == 1
    assert totals["disabled_attempts"] == 1
    assert totals["effective_calls"] == 1
    assert totals["success_rate"] == 1.0


def test_chat_json_records_success(monkeypatch):
    import server.app.core.llm as llm

    monkeypatch.setattr(
        llm,
        "_call_provider",
        lambda provider, messages, temperature, timeout, thinking: (
            '{"ok": true}', {"prompt_tokens": 12, "completion_tokens": 3},
        ),
    )
    parsed, meta = llm.chat_json("hi", _Out, max_retries=0)
    assert parsed.ok is True and meta["provider"] == "deepseek"
    with db_conn() as conn:
        ensure_llm_calls_table(conn)
        row = conn.execute(
            "SELECT kind, provider, model, fallback, ok, prompt_tokens, cost FROM llm_calls WHERE kind = 'chat_json'"
        ).fetchone()
    assert row["provider"] == "deepseek" and row["ok"] == 1 and row["fallback"] == 0
    assert row["prompt_tokens"] == 12 and row["cost"] > 0


def test_chat_json_records_fallback(monkeypatch):
    import server.app.core.llm as llm

    calls = {"n": 0}

    def fake_call(provider, messages, temperature, timeout, thinking):
        calls["n"] += 1
        if provider["name"] == "deepseek":
            raise llm.LLMError("primary down")
        return '{"ok": true}', {"prompt_tokens": 5, "completion_tokens": 2}

    monkeypatch.setattr(llm, "_call_provider", fake_call)
    parsed, meta = llm.chat_json("hi", _Out, max_retries=0)
    assert parsed.ok is True and meta["fallback"] is True and meta["provider"] == "dashscope"
    with db_conn() as conn:
        row = conn.execute(
            "SELECT provider, fallback, ok FROM llm_calls WHERE kind = 'chat_json' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["provider"] == "dashscope" and row["fallback"] == 1 and row["ok"] == 1


def test_usage_endpoint_via_test_client():
    from fastapi.testclient import TestClient

    from server.app.main import app

    client = TestClient(app)
    r = client.get("/api/observability/llm-usage", params={"days": 30})
    assert r.status_code == 200
    body = r.json()
    assert body["days"] == 30 and "totals" in body and "by_provider" in body
