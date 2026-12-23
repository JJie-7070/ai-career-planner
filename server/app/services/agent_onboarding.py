# -*- coding: utf-8 -*-
"""对话内上传简历建档服务：消费暂存附件 → 复用画像任务 → 绑定会话学生。"""

from pathlib import Path

from server.app.core.db import db_conn, get_conn
from server.app.services.agent_attachments import (
    claim_attachment,
    cleanup_attachment_file,
    get_attachment,
    mark_attachment,
)
from server.app.services.profile_tasks import run_profile_task, run_reprofile_task
from server.app.services.students import extract_from_resume_text


def _num(value):
    if isinstance(value, (int, float)) and float(value).is_integer():
        return int(value)
    return value


def _load_student_row(student_id: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, profile_json, completeness, competitiveness, user_id"
            " FROM students WHERE id = ?",
            (int(student_id),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def bind_session_student(session_id: int, student_id: int) -> None:
    """把会话绑定到新建/选中的学生（保留历史消息与用户归属）。"""
    with db_conn() as conn:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        conn.execute(
            "UPDATE agent_sessions SET student_id = ?, updated_at = datetime('now', 'localtime')"
            " WHERE id = ?",
            (int(student_id), int(session_id)),
        )


def run_attachment_profile_task(attachment_id: int, progress) -> dict:
    """任务主体：按附件 mode 新建或更新画像，成功后标记附件已消费。"""
    attachment = get_attachment(attachment_id)
    if attachment is None:
        raise ValueError(f"附件不存在：{attachment_id}")
    if not claim_attachment(attachment_id):
        raise ValueError("该简历附件已处理或已失效，请重新上传")
    staged = Path(attachment["file_path"])
    if not staged.exists():
        mark_attachment(attachment_id, "failed")
        raise ValueError("简历暂存文件已失效，请重新上传")
    text = attachment.get("text") or ""
    if not text.strip():
        mark_attachment(attachment_id, "failed")
        cleanup_attachment_file(attachment_id)
        raise ValueError("简历文本为空，无法生成画像")

    mode = attachment.get("mode") or "new"
    resume_meta = {"staged": staged, "file_name": attachment.get("file_name") or "resume", "text": text}
    try:
        if mode == "update":
            student_id = int(attachment.get("student_id") or 0)
            old_row = _load_student_row(student_id)
            if old_row is None:
                raise ValueError(f"当前画像不存在：{student_id}")
            result = run_reprofile_task(
                student_id, old_row, text, progress,
                resume_meta=resume_meta, archive_source="reupload",
            )
            action = "更新当前画像"
        else:
            result = run_profile_task(
                lambda: extract_from_resume_text(text),
                None,
                "resume",
                progress,
                resume_meta=resume_meta,
                user_id=attachment.get("user_id"),
            )
            student_id = int(result["student_id"])
            action = "新建画像"
    except Exception:
        mark_attachment(attachment_id, "failed")
        cleanup_attachment_file(attachment_id)
        raise

    mark_attachment(attachment_id, "consumed", student_id=student_id)
    profile = result.get("profile") or {}
    return {
        "status": "done",
        "student_id": student_id,
        "操作": action,
        "姓名": profile.get("姓名") or "",
        "学历": profile.get("学历") or "",
        "专业": profile.get("专业") or "",
        "完整度": _num(round(float(result.get("completeness") or 0), 1)),
        "竞争力": _num(result.get("competitiveness")),
        "技能摘录": list(profile.get("专业技能") or [])[:8],
        "原始简历已保存": True,
        "详情路由": f"/student?student_id={student_id}",
        "依据": "本次上传简历",
    }
