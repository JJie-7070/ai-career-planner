# -*- coding: utf-8 -*-
"""学生画像 API（SubTask 4.3，M2 异步化）。

- POST /api/students/resume   简历上传（multipart，docx/pdf）→ 同步解析校验 → 登记异步任务
- POST /api/students/profile  表单录入 → 校验 → 登记异步任务
- GET  /api/students/{id}     画像详情
- GET  /api/students          学生档案列表（M3）

长耗时部分（LLM 抽取 → 评分 → 入库）走 BackgroundTasks + tasks 表，
返回 task_id 供前端轮询真实进度（GET /api/tasks/{id}）。
"""

import json

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, ValidationError

from server.app.core.auth import get_optional_user
from server.app.core.ownership import assert_owner
from server.app.models.student import StudentFormInput
from server.app.services.resume_parser import ResumeParseError, parse_resume
from server.app.services.students import extract_from_form, extract_from_resume_text, save_student
from server.app.services.match_store import delete_by_student
from server.app.services.task_runner import submit_task
from server.app.core.db import get_conn
from server.app.core.db import ensure_agent_tables, ensure_learning_tables, ensure_match_results_table
from server.app.services.learning_plan import archive_profile, growth_series, last_profile_updated
from server.app.services.resume_store import commit_resume_upload, delete_resume_by_student, stage_resume_file

router = APIRouter(prefix="/api/students", tags=["students"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB


def _assert_student_access(row, user: dict | None) -> None:
    """学生归属校验（P2-1）：委托统一归属模块，保持与详情/列表口径一致。"""
    keys = row.keys() if hasattr(row, "keys") else []
    owner = row["user_id"] if "user_id" in keys else None
    assert_owner(owner, user)


def _user_id(user: dict | None) -> int | None:
    return int(user["uid"]) if user else None


def _run_profile_task(
    extract_fn,
    name_override: str | None,
    input_type: str,
    progress,
    resume_meta: dict | None = None,
    user_id: int | None = None,
) -> dict:
    """画像任务主体：LLM 抽取 → 评分 → 入库，返回与旧同步接口一致的 result。

    name_override：表单通道为用户填写的姓名；简历通道为 None（取抽取结果中的姓名）。
    resume_meta：简历通道保留原始文件与解析文本（阶段 C 简历优化 Skill 复用）。
    user_id：登录用户创建档案时绑定归属，用于列表与访问隔离。
    """
    progress(30, "提取画像要点（约十几秒）")
    result = extract_fn()
    progress(80, "计算完整度与竞争力评分")
    profile = result["profile"]
    name = (name_override if name_override else "") or profile.get("姓名", "")
    conn = get_conn()
    try:
        student_id = save_student(conn, name, input_type, result, user_id=user_id)
    finally:
        conn.close()
    if resume_meta:
        progress(90, "保存原始简历文件")
        commit_resume_upload(
            student_id, resume_meta["staged"], resume_meta["file_name"], resume_meta["text"]
        )
    progress(95, "完成画像生成")
    return {"student_id": student_id, "input_type": input_type, **result}


@router.post("/resume")
async def upload_resume(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 10MB 限制")
    try:
        resume_text = parse_resume(file.filename or "", data)
    except ResumeParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    staged = stage_resume_file(file.filename or "", data)
    task_id = submit_task(
        background_tasks,
        "student_profile",
        {"filename": file.filename or "", "source": "resume", "user_id": _user_id(user)},
        lambda progress: _run_profile_task(
            lambda: extract_from_resume_text(resume_text), None, "resume", progress,
            resume_meta={"staged": staged, "file_name": file.filename or "", "text": resume_text},
            user_id=_user_id(user),
        ),
    )
    return {"task_id": task_id, "type": "student_profile"}


@router.post("/profile")
def submit_profile(
    background_tasks: BackgroundTasks,
    form: StudentFormInput,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    if not any([form.专业技能, form.项目经历, form.实习经历, form.校园经历, form.自我评价]):
        raise HTTPException(status_code=400, detail="请至少填写专业技能、项目经历、实习经历、校园经历或自我评价之一")

    task_id = submit_task(
        background_tasks,
        "student_profile",
        {"source": "form", "姓名": form.姓名 or "", "user_id": _user_id(user)},
        lambda progress: _run_profile_task(
            lambda: extract_from_form(form), form.姓名 or "", "form", progress,
            user_id=_user_id(user),
        ),
    )
    return {"task_id": task_id, "type": "student_profile"}


@router.get("")
def list_students(
    keyword: str | None = Query(None, description="按姓名/专业模糊过滤"),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """学生档案列表（M3）：画像摘要 + 关联报告数；登录用户仅返回本人档案，匿名仅见未绑定历史档案。"""
    conn = get_conn()
    try:
        conds: list[str] = []
        params: list = []
        if user:
            conds.append("s.user_id = ?")
            params.append(int(user["uid"]))
        else:
            conds.append("s.user_id IS NULL")
        if keyword:
            conds.append("(s.name LIKE ? OR s.profile_json LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = conn.execute(
            "SELECT s.id, s.name, s.input_type, s.profile_json, s.completeness, s.competitiveness,"
            " s.remark, s.created_at,"
            " (SELECT COUNT(*) FROM reports r WHERE r.student_id = s.id) AS report_count"
            " FROM students s " + where + " ORDER BY s.id DESC",
            tuple(params),
        ).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        try:
            profile = json.loads(row["profile_json"])
        except (ValueError, TypeError):
            profile = {}
        items.append(
            {
                "student_id": row["id"],
                "name": row["name"],
                "input_type": row["input_type"],
                "学历": profile.get("学历", ""),
                "专业": profile.get("专业", ""),
                "completeness": row["completeness"],
                "competitiveness": row["competitiveness"],
                "remark": row["remark"] or "",
                "report_count": row["report_count"],
                "created_at": row["created_at"],
            }
        )
    return {"items": items}


@router.delete("/{student_id}")
def delete_student(student_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    """删除学生档案（M3）：级联删除报告、匹配历史、画像历史、学习计划与 Agent 会话。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, user_id FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
        _assert_student_access(row, user)
        ensure_learning_tables(conn)
        ensure_match_results_table(conn)
        ensure_agent_tables(conn)
        # 计划任务经 plan_id 子查询级联
        conn.execute(
            "DELETE FROM learning_tasks WHERE plan_id IN "
            "(SELECT id FROM learning_plans WHERE student_id = ?)",
            (student_id,),
        )
        conn.execute("DELETE FROM learning_plans WHERE student_id = ?", (student_id,))
        conn.execute("DELETE FROM profile_history WHERE student_id = ?", (student_id,))
        conn.execute("DELETE FROM reports WHERE student_id = ?", (student_id,))
        delete_by_student(conn, student_id)  # P0：级联清除匹配历史
        conn.execute(
            "DELETE FROM agent_messages WHERE session_id IN "
            "(SELECT id FROM agent_sessions WHERE student_id = ?)",
            (student_id,),
        )
        conn.execute("DELETE FROM agent_sessions WHERE student_id = ?", (student_id,))
        conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
        conn.commit()
    finally:
        conn.close()
    # 简历原始文件/优化文档与面试记录级联清理（新表 + 本地文件）
    delete_resume_by_student(student_id)
    try:
        from server.app.services.interview import delete_interview_by_student

        delete_interview_by_student(student_id)
    except Exception:  # noqa: BLE001 面试模块尚未启用时忽略
        pass
    return {"deleted": student_id, "name": row["name"]}


@router.post("/{student_id}/re-upload")
async def reupload_profile(
    student_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """画像更新（三期 3.3）：旧画像存档 profile_history，主表 UPDATE（id 不变，name 保留）。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, profile_json, completeness, competitiveness, user_id"
            " FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
    _assert_student_access(row, user)

    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 10MB 限制")
    try:
        resume_text = parse_resume(file.filename or "", data)
    except ResumeParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    staged = stage_resume_file(file.filename or "", data)
    task_id = submit_task(
        background_tasks,
        "student_reprofile",
        {"student_id": student_id, "filename": file.filename or "", "user_id": _user_id(user)},
        lambda progress: _run_reprofile_task(
            student_id, row, resume_text, progress,
            resume_meta={"staged": staged, "file_name": file.filename or "", "text": resume_text},
        ),
    )
    return {"task_id": task_id, "type": "student_reprofile"}


def _run_reprofile_task(student_id: int, old_row, resume_text: str, progress, resume_meta: dict | None = None) -> dict:
    """re-upload 任务主体：存档旧画像 → LLM 抽取 → 更新主表（id/name 不变）。"""
    progress(15, "保留历史版本")
    archive_profile(
        student_id, old_row["profile_json"], old_row["completeness"], old_row["competitiveness"],
        source="reupload",
    )
    progress(30, "提取画像要点（约十几秒）")
    result = extract_from_resume_text(resume_text)
    progress(80, "计算评分并更新画像")
    profile = result["profile"]
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE students SET profile_json = ?, completeness = ?, competitiveness = ?, "
            "input_type = 'resume', created_at = datetime('now', 'localtime') WHERE id = ?",
            (
                json.dumps(profile, ensure_ascii=False),
                result.get("completeness"),
                result.get("competitiveness"),
                student_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    if resume_meta:
        progress(90, "保存原始简历文件")
        commit_resume_upload(
            student_id, resume_meta["staged"], resume_meta["file_name"], resume_meta["text"]
        )
    progress(95, "画像更新完成")
    return {"student_id": student_id, "updated": True, **result}


@router.get("/{student_id}/growth")
def student_growth(
    student_id: int,
    job_code: str | None = Query(None),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """成长序列：匹配历史（single/compare）+ 画像更新事件（前端画分隔标注）。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT user_id FROM students WHERE id = ?", (student_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
    _assert_student_access(row, user)
    data = growth_series(student_id, job_code)
    data["profile_updated_at"] = last_profile_updated(student_id)
    return data


class StudentRemarkRequest(BaseModel):
    """档案备注：用于区分同一账号下的多份画像档案。"""

    remark: str = Field(default="", max_length=40)


@router.patch("/{student_id}/remark")
def update_student_remark(
    student_id: int,
    req: StudentRemarkRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, user_id FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
        _assert_student_access(row, user)
        remark = " ".join((req.remark or "").split())[:40]
        conn.execute("UPDATE students SET remark = ? WHERE id = ?", (remark, student_id))
        conn.commit()
    finally:
        conn.close()
    return {"student_id": student_id, "remark": remark}


@router.get("/{student_id}")
def get_student(student_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT id, name, input_type, profile_json, completeness, competitiveness, remark,"
        " created_at, user_id FROM students WHERE id = ?",
        (student_id,),
    ).fetchone()
    conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
    _assert_student_access(row, user)
    return {
        "student_id": row["id"],
        "name": row["name"],
        "input_type": row["input_type"],
        "profile": json.loads(row["profile_json"]),
        "completeness": row["completeness"],
        "competitiveness": row["competitiveness"],
        "remark": row["remark"] or "",
        "created_at": row["created_at"],
    }
