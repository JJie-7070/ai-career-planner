# -*- coding: utf-8 -*-
"""Agent 输入框附件暂存服务（对话内上传简历建档）。

- 文件在请求内完成确定性解析（parse_resume），暂存原始文件并登记 agent_attachments；
- 真正的画像 LLM 抽取由 Agent 循环中的建档步骤消费附件后执行；
- 附件一次性消费；过期/失败清理暂存文件，避免磁盘残留。
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

from server.app.core.db import db_conn, get_conn


def _row_to_dict(row) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    try:
        payload = json.loads(data.get("text_json") or "{}")
        data["text"] = payload.get("text", "") if isinstance(payload, dict) else str(payload)
    except (ValueError, TypeError):
        data["text"] = str(data.get("text_json") or "")
    return data


def create_attachment(
    session_id: int,
    user_id: int | None,
    file_name: str,
    staged_path: Path | str,
    text: str,
    mode: str = "new",
    student_id: int = 0,
) -> dict:
    """登记暂存附件，返回附件行（含 id）。"""
    payload = json.dumps({"text": text}, ensure_ascii=False)
    with db_conn() as conn:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        cur = conn.execute(
            "INSERT INTO agent_attachments"
            " (session_id, user_id, file_name, file_path, text_json, mode, student_id, status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'staged')",
            (
                int(session_id),
                int(user_id) if user_id is not None else None,
                file_name,
                str(staged_path),
                payload,
                mode if mode in ("new", "update") else "new",
                int(student_id or 0),
            ),
        )
        attachment_id = int(cur.lastrowid)
    return get_attachment(attachment_id) or {}


def get_attachment(attachment_id: int) -> dict | None:
    conn = get_conn()
    try:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        row = conn.execute(
            "SELECT * FROM agent_attachments WHERE id = ?", (int(attachment_id),)
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row)


def claim_attachment(attachment_id: int) -> bool:
    """原子占用附件（staged → processing）：并发或重试请求只有一个能抢到。"""
    with db_conn() as conn:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        cur = conn.execute(
            "UPDATE agent_attachments SET status = 'processing'"
            " WHERE id = ? AND status = 'staged'",
            (int(attachment_id),),
        )
        return cur.rowcount == 1


def mark_attachment(attachment_id: int, status: str, student_id: int | None = None) -> None:
    """更新附件状态（consumed / failed / expired）。"""
    with db_conn() as conn:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        if status == "consumed":
            conn.execute(
                "UPDATE agent_attachments SET status = ?, student_id = COALESCE(?, student_id),"
                " consumed_at = datetime('now', 'localtime') WHERE id = ?",
                (status, int(student_id) if student_id is not None else None, int(attachment_id)),
            )
        else:
            conn.execute(
                "UPDATE agent_attachments SET status = ? WHERE id = ?",
                (status, int(attachment_id)),
            )


def _delete_staged_file(row: dict) -> None:
    path = str(row.get("file_path") or "")
    if not path:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def cleanup_attachment_file(attachment_id: int) -> None:
    row = get_attachment(attachment_id)
    if row:
        _delete_staged_file(row)


def cleanup_expired_attachments(max_age_hours: int = 24) -> int:
    """清理过期未消费附件（含失败与卡住的 processing，删除暂存文件与记录），返回清理条数。"""
    cutoff = (datetime.now() - timedelta(hours=max_age_hours)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        from server.app.core.db import ensure_agent_tables

        ensure_agent_tables(conn)
        rows = conn.execute(
            "SELECT id, file_path FROM agent_attachments"
            " WHERE status IN ('staged', 'processing', 'failed') AND created_at < ?",
            (cutoff,),
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        for r in rows:
            _delete_staged_file(dict(r))
        if ids:
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"DELETE FROM agent_attachments WHERE id IN ({placeholders})", ids
            )
            conn.commit()
    finally:
        conn.close()
    return len(ids)
