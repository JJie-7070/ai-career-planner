# -*- coding: utf-8 -*-
"""只读观测统计（P2-4）：聚合 llm_calls 表的调用量、成功率、降级、缓存、成本与耗时。"""

from server.app.core.db import db_conn, ensure_llm_calls_table


def _row_dict(row) -> dict:
    out = {}
    for key in row.keys():
        value = row[key]
        out[key] = round(value, 4) if isinstance(value, float) else value
    return out


def llm_usage_summary(days: int = 7, recent_limit: int = 20) -> dict:
    """最近 N 天 LLM 调用汇总：总量、按 provider/model、按任务类型、最近明细。"""
    days = min(max(int(days), 1), 90)
    window = f"-{days} days"
    with db_conn() as conn:
        ensure_llm_calls_table(conn)
        totals = conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(ok), 0) AS ok_calls,"
            " COALESCE(SUM(fallback), 0) AS fallbacks, COALESCE(SUM(cached), 0) AS cache_hits,"
            " COALESCE(SUM(CASE WHEN provider = 'local-distill' AND ok = 0"
            "   AND error LIKE '%未启用%' THEN 1 ELSE 0 END), 0) AS disabled_attempts,"
            " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
            " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
            " COALESCE(SUM(cost), 0) AS cost,"
            " COALESCE(AVG(CASE WHEN ok = 1 THEN latency_s END), 0) AS avg_latency_s"
            " FROM llm_calls WHERE created_at >= datetime('now', 'localtime', ?)",
            (window,),
        ).fetchone()
        by_provider = conn.execute(
            "SELECT provider, model, COUNT(*) AS calls, COALESCE(SUM(ok), 0) AS ok_calls,"
            " COALESCE(SUM(fallback), 0) AS fallbacks, COALESCE(SUM(cached), 0) AS cache_hits,"
            " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
            " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
            " COALESCE(SUM(cost), 0) AS cost,"
            " COALESCE(AVG(latency_s), 0) AS avg_latency_s"
            " FROM llm_calls WHERE created_at >= datetime('now', 'localtime', ?)"
            " GROUP BY provider, model ORDER BY calls DESC",
            (window,),
        ).fetchall()
        by_kind = conn.execute(
            "SELECT kind, COUNT(*) AS calls, COALESCE(SUM(ok), 0) AS ok_calls,"
            " COALESCE(SUM(fallback), 0) AS fallbacks, COALESCE(SUM(cached), 0) AS cache_hits"
            " FROM llm_calls WHERE created_at >= datetime('now', 'localtime', ?)"
            " GROUP BY kind ORDER BY calls DESC",
            (window,),
        ).fetchall()
        recent = conn.execute(
            "SELECT id, kind, provider, model, fallback, cached, ok, latency_s,"
            " prompt_tokens, completion_tokens, cost, error, created_at"
            " FROM llm_calls WHERE created_at >= datetime('now', 'localtime', ?)"
            " ORDER BY id DESC LIMIT ?",
            (window, int(recent_limit)),
        ).fetchall()

    total_dict = _row_dict(totals)
    calls = total_dict.get("calls", 0) or 0
    ok_calls = total_dict.get("ok_calls", 0) or 0
    disabled = total_dict.get("disabled_attempts", 0) or 0
    effective_calls = max(calls - disabled, 0)
    # 本地蒸馏未启用属于配置关闭而非调用失败，不计入可用性成功率分母
    total_dict["effective_calls"] = effective_calls
    total_dict["success_rate"] = round(ok_calls / effective_calls, 4) if effective_calls else 0.0
    return {
        "days": days,
        "totals": total_dict,
        "by_provider": [_row_dict(r) for r in by_provider],
        "by_kind": [_row_dict(r) for r in by_kind],
        "recent": [_row_dict(r) for r in recent],
    }
