# -*- coding: utf-8 -*-
"""学习计划 API（扩展迭代三期 3.3）。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server.app.core.auth import get_optional_user
from server.app.core.errors import service_error
from server.app.core.ownership import assert_student_access
from server.app.services.learning_plan import (
    add_task,
    append_interview_tasks,
    create_plan,
    delete_plan,
    delete_task,
    get_plan,
    list_plans,
    reactivate_plan,
    regenerate_plan,
    sync_task_to_profile,
    update_plan_fields,
    update_task_fields,
    update_task_status,
)

router = APIRouter(prefix="/api/plans", tags=["plans"])


class PlanCreateRequest(BaseModel):
    """计划生成请求：播种源自动收集；weak_skills/extra_skills 为显式补充候选。"""

    student_id: int
    job_code: str | None = Field(default=None, description="目标岗位编码（无报告时用于匹配短板播种）")
    weekly_hours: int = Field(ge=1, le=40, description="每周可投入小时数（计划校准参数）")
    weak_skills: list[str] | None = Field(default=None, description="面试薄弱技能（缺省时读最近模拟面试评估）")
    extra_skills: list[str] | None = Field(default=None, description="探方向缺失技能（显式加入计划）")
    interview_session_id: int | None = Field(default=None, description="指定本场已完成面试评估作为薄弱技能来源")


class InterviewAppendRequest(BaseModel):
    """把指定场次面试的薄弱技能追加到当前计划。"""

    interview_session_id: int
    weak_skills: list[str] | None = Field(default=None, description="显式指定薄弱技能（缺省读该场面试评估）")


class PlanRegenerateRequest(BaseModel):
    """按原计划重新生成：岗位由计划本身决定，不接受外部传入岗位。"""

    weekly_hours: int | None = Field(default=None, ge=1, le=40)
    interview_session_id: int | None = Field(default=None, description="可选：同岗位面试场次薄弱技能来源")


class TaskAddRequest(BaseModel):
    阶段: str = Field(default="短期")
    事项: str = Field(min_length=1)
    预计投入: str = ""
    验收标准: str = ""
    资源起点: str = ""


class PlanPatchRequest(BaseModel):
    title: str | None = None
    weekly_hours: int | None = Field(default=None, ge=1, le=40)


class TaskPatchRequest(BaseModel):
    status: str | None = Field(default=None, description="pending / done")
    title: str | None = None
    事项: str | None = None
    阶段: str | None = None
    预计投入: str | None = None
    estimated_hours: float | None = Field(default=None, ge=0)
    estimated_weeks: float | None = Field(default=None, ge=0)
    验收标准: str | None = None
    验收项: list[str] | None = None
    资源起点: str | None = None


def _assert_plan_active(plan: dict) -> None:
    if plan.get("status") == "archived":
        raise HTTPException(status_code=400, detail="旧计划只能查看，不能修改")


def _assert_plan_access(plan_id: int, user: dict | None) -> dict:
    """计划归属校验：先确认计划存在，再按计划所属学生校验访问权限。"""
    data = get_plan(plan_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    assert_student_access(data["student_id"], user)
    return data


@router.post("")
def create(req: PlanCreateRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    """生成学习计划（同步：LLM 一次调用细化里程碑，约 10-20s）。"""
    assert_student_access(req.student_id, user)
    try:
        return create_plan(
            req.student_id,
            req.job_code,
            req.weekly_hours,
            req.weak_skills,
            req.extra_skills,
            req.interview_session_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 LLM 运行时失败
        raise service_error("计划生成失败", exc)


@router.get("")
def list_all(student_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    assert_student_access(student_id, user)
    return {"items": list_plans(student_id)}


@router.get("/{plan_id}")
def detail(plan_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    return _assert_plan_access(plan_id, user)


@router.patch("/{plan_id}")
def patch_plan(
    plan_id: int,
    req: PlanPatchRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    data = _assert_plan_access(plan_id, user)
    _assert_plan_active(data)
    try:
        updated = update_plan_fields(plan_id, req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if updated is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return updated


@router.post("/{plan_id}/tasks/from-interview")
def append_from_interview(
    plan_id: int,
    req: InterviewAppendRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """把指定场次面试的薄弱技能追加到当前计划（保留进度，不归档计划）。"""
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    try:
        return append_interview_tasks(
            plan_id, req.interview_session_id, req.weak_skills
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 LLM 运行时失败
        raise service_error("追加面试任务失败", exc)


@router.post("/{plan_id}/regenerate")
def regenerate(
    plan_id: int,
    req: PlanRegenerateRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """按原计划的学生与岗位重新生成计划，原同岗位当前计划转为旧计划。"""
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    try:
        return regenerate_plan(plan_id, req.weekly_hours, req.interview_session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 LLM 运行时失败
        raise service_error("计划重新生成失败", exc)


@router.post("/{plan_id}/tasks")
def add(plan_id: int, req: TaskAddRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    data = add_task(plan_id, req.model_dump())
    if data is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return data


@router.patch("/{plan_id}/tasks/{task_id}")
def patch(
    plan_id: int,
    task_id: int,
    req: TaskPatchRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    payload = req.model_dump(exclude_none=True)
    try:
        if payload.keys() == {"status"}:
            data = update_task_status(plan_id, task_id, payload["status"])
        else:
            status = payload.pop("status", None)
            data = update_task_fields(plan_id, task_id, payload)
            if data is not None and status is not None:
                data = update_task_status(plan_id, task_id, status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if data is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")
    return data


@router.post("/{plan_id}/tasks/{task_id}/sync-profile")
def sync_profile(
    plan_id: int,
    task_id: int,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """任务完成事实同步学生画像（D5）：增量更新画像，并自动刷新当前岗位匹配结果。"""
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    try:
        return sync_task_to_profile(task_id, plan_id=plan_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{plan_id}/tasks/{task_id}")
def remove_task(
    plan_id: int,
    task_id: int,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    plan = _assert_plan_access(plan_id, user)
    _assert_plan_active(plan)
    data = delete_task(plan_id, task_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return data


@router.post("/{plan_id}/reactivate")
def reactivate(plan_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    """旧计划设为当前计划：原当前计划自动转为旧计划，画像不回滚。"""
    plan = _assert_plan_access(plan_id, user)
    if plan.get("status") == "active":
        raise HTTPException(status_code=400, detail="该计划已经是当前计划")
    updated = reactivate_plan(plan_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return updated


@router.delete("/{plan_id}")
def remove(plan_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    _assert_plan_access(plan_id, user)
    deleted = delete_plan(plan_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return {"deleted": plan_id}
