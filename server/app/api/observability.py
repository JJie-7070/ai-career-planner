# -*- coding: utf-8 -*-
"""只读观测 API（P2-4）：LLM 调用汇总统计（不提供任何写接口）。"""

from fastapi import APIRouter, Query

from server.app.services.observability import llm_usage_summary

router = APIRouter(prefix="/api/observability", tags=["observability"])


@router.get("/llm-usage")
def llm_usage(days: int = Query(7, ge=1, le=90)) -> dict:
    """最近 N 天 LLM 调用统计：总量、按 Provider/模型、按调用类型、最近明细。"""
    return llm_usage_summary(days)
