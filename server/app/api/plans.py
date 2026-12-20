# -*- coding: utf-8 -*-
"""学习计划 API（扩展迭代三期 3.3）。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server.app.core.auth import get_optional_user
from server.app.core.errors import service_error
from server.app.core.ownership import assert_student_access
from server.app.services.learning_plan import (
    add_task,
    create_plan,
    delete_plan,
    delete_task,
    get_plan,
    list_plans,
    sync_task_to_profile,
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


class TaskAddRequest(BaseModel):
    阶段: str = Field(default="短期")
    事项: str = Field(min_length=1)
    预计投入: str = ""
    验收标准: str = ""
    资源起点: str = ""


class TaskPatchRequest(BaseModel):
    status: str = Field(description="pending / done")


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
            req.student_id, req.job_code, req.weekly_hours, req.weak_skills, req.extra_skills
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


@router.post("/{plan_id}/tasks")
def add(plan_id: int, req: TaskAddRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    _assert_plan_access(plan_id, user)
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
    _assert_plan_access(plan_id, user)
    try:
        data = update_task_status(plan_id, task_id, req.status)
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
    """任务完成事实同步学生画像（D5）：确认式确定性增量更新（无 LLM）。"""
    _assert_plan_access(plan_id, user)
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
    _assert_plan_access(plan_id, user)
    data = delete_task(plan_id, task_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return data


@router.delete("/{plan_id}")
def remove(plan_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    _assert_plan_access(plan_id, user)
    deleted = delete_plan(plan_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"学习计划不存在：{plan_id}")
    return {"deleted": plan_id}
