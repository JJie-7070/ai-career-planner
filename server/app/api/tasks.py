# -*- coding: utf-8 -*-
"""异步任务查询 API（M2）。

- GET /api/tasks/{task_id}  任务状态与真实进度（前端轮询入口）
"""

from fastapi import APIRouter, Depends, HTTPException

from server.app.core.auth import get_optional_user
from server.app.core.ownership import assert_student_access
from server.app.services.task_runner import get_task, get_task_payload

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("/{task_id}")
def get_one(task_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    data = get_task(task_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")
    payload = get_task_payload(task_id) or {}
    owner_uid = payload.get("user_id")
    if owner_uid and (not isinstance(user, dict) or int(user.get("uid", 0)) != int(owner_uid)):
        raise HTTPException(status_code=403, detail="该任务不属于当前登录用户，禁止访问")
    student_id = payload.get("student_id")
    if student_id:
        assert_student_access(int(student_id), user)
    return data
