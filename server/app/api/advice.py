# -*- coding: utf-8 -*-
"""行动闭环建议 API（扩展迭代三期）：简历优化建议 / 面试准备包 / 逐题演练。

3.1 简历优化建议：同步（LLM 非思考 + 缓存，约 10-20s，axios 60s 超时内）
3.2 面试准备包：异步任务（分组题量大，10-20s 走任务 + 前端轮询）
3.2b 逐题演练反馈：同步（单题 2-5s）
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from server.app.core.auth import get_optional_user
from server.app.core.db import get_conn
from server.app.core.errors import service_error
from server.app.core.ownership import assert_student_access
from server.app.services.interview_prep import (
    build_answer_feedback,
    export_cheatsheet_docx,
    extract_cheatsheet,
    filter_and_score_prep,
    generate_prep_draft,
)
from server.app.services.resume_advice import generate_resume_advice
from server.app.services.task_runner import get_task, get_task_payload, submit_task

router = APIRouter(prefix="/api/advice", tags=["advice"])


class ResumeAdviceRequest(BaseModel):
    """简历优化建议请求。"""

    student_id: int = Field(description="students 表 id")
    job_code: str = Field(description="职位编码")


class InterviewPrepRequest(BaseModel):
    """面试准备包请求。"""

    student_id: int
    job_code: str


class AnswerFeedbackRequest(BaseModel):
    """演练单题反馈请求。"""

    问题: str
    考察点: str = ""
    参考要点: list[str] = Field(default_factory=list)
    学生作答: str = Field(min_length=1)


@router.post("/resume")
def resume_advice(req: ResumeAdviceRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    """简历优化建议（同步）：确定性差距 + LLM 改写建议 + KB 方法论引用。"""
    assert_student_access(req.student_id, user)
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM jobs WHERE 职位编码 = ?", (req.job_code,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"岗位不存在：{req.job_code}")
    finally:
        conn.close()
    try:
        return generate_resume_advice(req.student_id, req.job_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 LLM 运行时失败
        raise service_error("建议生成失败", exc)


@router.post("/interview")
def interview_prep(
    background_tasks: BackgroundTasks,
    req: InterviewPrepRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """面试准备包（异步任务）：技能集约束题组 + 准备度评分。"""
    assert_student_access(req.student_id, user)
    conn = get_conn()
    try:
        job_row = conn.execute(
            "SELECT 职位名称 FROM jobs WHERE 职位编码 = ?", (req.job_code,)
        ).fetchone()
        if job_row is None:
            raise HTTPException(status_code=404, detail=f"岗位不存在：{req.job_code}")
    finally:
        conn.close()
    task_id = submit_task(
        background_tasks,
        "interview_prep",
        {"student_id": req.student_id, "job_code": req.job_code},
        lambda progress: _run_prep_task(req.student_id, req.job_code, progress),
    )
    return {"task_id": task_id, "type": "interview_prep"}


def _run_prep_task(student_id: int, job_code: str, progress) -> dict:
    draft = generate_prep_draft(student_id, job_code, progress)
    progress(80, "整理准备度评估")
    return filter_and_score_prep(draft, student_id, job_code)


@router.post("/interview/answer")
def answer_feedback(req: AnswerFeedbackRequest) -> dict:
    """演练单题反馈（同步）：确定性要点覆盖比对 + LLM 改进句。"""
    try:
        return build_answer_feedback(req.问题, req.参考要点, req.学生作答).model_dump()
    except Exception as exc:  # noqa: BLE001 LLM 运行时失败
        raise service_error("反馈生成失败", exc)


DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/interview/{task_id}/cheatsheet")
def interview_cheatsheet(task_id: int, user: dict | None = Depends(get_optional_user)) -> Response:
    """速览卡 docx 下载（四件套之三：临场一页纸，零 LLM 成本）。"""
    task = get_task(task_id)
    if task is None or task["type"] != "interview_prep" or task["status"] != "done":
        raise HTTPException(status_code=404, detail=f"面试准备包任务不存在或未完成：{task_id}")
    payload = get_task_payload(task_id) or {}
    student_id = payload.get("student_id")
    if student_id:
        assert_student_access(int(student_id), user)
    result = task.get("result") or {}
    prep = result.get("prep") or {}
    sheet = extract_cheatsheet(prep)
    content = export_cheatsheet_docx(sheet, job_name=result.get("职位名称", ""))
    return Response(
        content=content,
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=interview_cheatsheet_{task_id}.docx"},
    )
