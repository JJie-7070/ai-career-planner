# -*- coding: utf-8 -*-
"""画像生成/更新任务主体（从 students API 抽出，供页面接口与 Agent 附件建档复用）。"""

import json

from server.app.core.db import get_conn
from server.app.services.learning_plan import archive_profile
from server.app.services.resume_store import commit_resume_upload
from server.app.services.students import extract_from_resume_text, save_student


def run_profile_task(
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


def run_reprofile_task(
    student_id: int,
    old_row,
    resume_text: str,
    progress,
    resume_meta: dict | None = None,
    archive_source: str = "reupload",
) -> dict:
    """画像更新任务主体：抽取成功后再归档旧画像，避免失败产生空变更历史。"""
    progress(15, "提取画像要点（约十几秒）")
    result = extract_from_resume_text(resume_text)
    progress(70, "保留历史版本")
    archive_profile(
        student_id, old_row["profile_json"], old_row["completeness"], old_row["competitiveness"],
        source=archive_source,
    )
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
