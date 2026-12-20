# -*- coding: utf-8 -*-
"""群体洞察 API（扩展迭代二期）。"""

from fastapi import APIRouter, BackgroundTasks, Depends

from server.app.core.auth import get_optional_user
from server.app.core.ownership import accessible_student_ids
from server.app.services.insights import (
    demand_insights,
    get_matrix,
    gap_insights,
    run_matrix_task,
    supply_insights,
)
from server.app.services.task_runner import submit_task

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/demand")
def demand() -> dict:
    """需求侧：行业分布 + 技能需求频次（job_skill_stats 缓存）。"""
    return demand_insights()


@router.get("/supply")
def supply() -> dict:
    """供给侧：学生画像聚合。"""
    return supply_insights()


@router.get("/gap")
def gap(top_n: int = 15) -> dict:
    """缺口分析：需求占比 − 供给占比，确定性排序。"""
    return gap_insights(top_n=min(max(top_n, 1), 60))


@router.get("/matrix")
def matrix(limit_students: int = 50, user: dict | None = Depends(get_optional_user)) -> dict:
    """最新批次的 学生×岗位 总分矩阵（仅返回当前访问者可见学生）。"""
    return get_matrix(
        limit_students=min(max(limit_students, 5), 100),
        allowed_student_ids=set(accessible_student_ids(user)),
    )


@router.post("/matrix/precompute")
def precompute(background_tasks: BackgroundTasks, limit_students: int = 50) -> dict:
    """触发矩阵预计算异步任务（纯确定性，无 LLM 成本）。"""
    task_id = submit_task(
        background_tasks,
        "matrix_precompute",
        {"limit_students": limit_students},
        lambda progress: run_matrix_task(progress, limit_students=min(max(limit_students, 5), 100)),
    )
    return {"task_id": task_id, "type": "matrix_precompute"}
