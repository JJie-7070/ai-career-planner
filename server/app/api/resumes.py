# -*- coding: utf-8 -*-
"""简历优化 Skill API（阶段 C）。

- GET  /api/resumes/templates                  内置模板列表
- GET  /api/resumes/overview?student_id=       最新原始简历 + 优化历史（求职准备页首屏）
- POST /api/resumes/upload?student_id=         仅保存原始简历（供简历优化读取，不改动现有画像）
- POST /api/resumes/optimize                   发起优化异步任务（复用 tasks 表与轮询）
- GET  /api/resumes/documents?student_id=      优化简历历史列表
- GET  /api/resumes/documents/{id}?student_id= 详情 + 结构化 diff（changes/rejected/suggestions）
- GET  /api/resumes/documents/{id}/download?student_id=  下载优化后的 docx
"""

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from server.app.core.auth import get_optional_user
from server.app.core.db import get_conn
from server.app.core.ownership import assert_student_access
from server.app.models.resume import ResumeOptimizeRequest
from server.app.services.resume_parser import ResumeParseError, parse_resume
from server.app.services.resume_skill import (
    TEMPLATES,
    ResumeSkillError,
    get_template,
    run_optimize_task,
)
from server.app.services.resume_store import (
    abs_path,
    commit_resume_upload,
    get_resume_document,
    latest_upload,
    list_resume_documents,
    stage_resume_file,
)
from server.app.services.task_runner import submit_task

router = APIRouter(prefix="/api/resumes", tags=["resumes"])
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _job_exists(job_code: str) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT 职位名称, 公司全称 FROM jobs WHERE 职位编码 = ?", (job_code,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


@router.get("/templates")
def templates() -> dict:
    return {"items": TEMPLATES}


@router.get("/overview")
def overview(
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    upload = latest_upload(student_id)
    latest = None
    if upload is not None:
        latest = {
            "id": upload["id"],
            "file_name": upload["file_name"],
            "created_at": upload["created_at"],
        }
    return {
        "student_id": student_id,
        "latest_upload": latest,
        "templates": TEMPLATES,
        "documents": list_resume_documents(student_id),
    }


@router.post("/upload")
async def upload(
    student_id: int = Query(..., gt=0),
    file: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """保存原始简历（只入 resume_uploads，不重新调用 LLM 抽取画像）。

    用于表单录入学生补齐原始简历以使用简历优化；已有画像事实保持不变。
    """
    assert_student_access(student_id, user)
    data = await file.read()
    filename = file.filename or "resume.docx"
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 10MB 限制")
    try:
        text = parse_resume(filename, data)
    except ResumeParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    staged = stage_resume_file(filename, data)
    upload_id = commit_resume_upload(student_id, staged, filename, text)
    upload_row = latest_upload(student_id) or {}
    return {
        "upload_id": upload_id,
        "file_name": upload_row.get("file_name", filename),
        "created_at": upload_row.get("created_at", ""),
    }


@router.post("/optimize")
def optimize(
    background_tasks: BackgroundTasks,
    req: ResumeOptimizeRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(req.student_id, user)
    job = _job_exists(req.job_code)
    if job is None:
        raise HTTPException(status_code=404, detail=f"岗位不存在：{req.job_code}")
    try:
        get_template(req.template_id)
    except ResumeSkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    upload = latest_upload(req.student_id)
    if upload is None:
        raise HTTPException(status_code=400, detail="当前学生还没有保存的原始简历，请先在我的画像上传简历")
    task_id = submit_task(
        background_tasks,
        "resume_optimize",
        {"student_id": req.student_id, "job_code": req.job_code, "template_id": req.template_id},
        lambda progress: run_optimize_task(
            req.student_id, req.job_code, req.template_id,
            source_upload_id=upload["id"], progress=progress,
        ),
    )
    return {"task_id": task_id, "type": "resume_optimize"}


@router.get("/documents")
def documents(
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    return {"items": list_resume_documents(student_id)}


@router.get("/documents/{doc_id}")
def document_detail(
    doc_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    doc = get_resume_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"优化简历不存在：{doc_id}")
    if int(doc["student_id"]) != int(student_id):
        raise HTTPException(status_code=403, detail="该简历文档不属于当前学生，禁止访问")
    assert_student_access(student_id, user)
    return doc


@router.get("/documents/{doc_id}/download")
def document_download(
    doc_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
):
    doc = get_resume_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"优化简历不存在：{doc_id}")
    if int(doc["student_id"]) != int(student_id):
        raise HTTPException(status_code=403, detail="该简历文档不属于当前学生，禁止下载")
    assert_student_access(student_id, user)
    path = abs_path(doc["output_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="优化简历文件已丢失，请重新生成")
    return FileResponse(
        path=str(path),
        media_type=DOCX_MEDIA_TYPE,
        filename=f"resume_optimized_{doc_id}.docx",
    )
