# -*- coding: utf-8 -*-
"""原始简历与优化后文档的存储（阶段 C）。

- 文件落 data/processed/resumes/（已被 .gitignore 排除），DB 只存元数据与相对路径
- 原始简历不覆盖：每次上传/更新追加一条 resume_uploads；优化产物独立 docx + PDF
- 删除学生时级联清理两张表与该学生目录
"""

import json
import shutil
import uuid
from pathlib import Path

from server.app.core.db import ROOT, get_conn

RESUME_DIR = ROOT / "data" / "processed" / "resumes"
PENDING_DIR_NAME = "_pending"

RESUME_DDL = """
CREATE TABLE IF NOT EXISTS resume_uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    file_name TEXT DEFAULT '',
    file_path TEXT NOT NULL,
    text_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_ru_student ON resume_uploads(student_id, id);
CREATE TABLE IF NOT EXISTS resume_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT NOT NULL,
    template_id TEXT NOT NULL,
    source_upload_id INTEGER DEFAULT 0,
    output_path TEXT NOT NULL,
    diff_json TEXT NOT NULL,
    pdf_path TEXT DEFAULT '',
    pdf_status TEXT DEFAULT '',
    pdf_error TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_rd_student ON resume_documents(student_id, id);
"""

_RESUME_DOCUMENT_MIGRATIONS = (
    ("pdf_path", "TEXT DEFAULT ''"),
    ("pdf_status", "TEXT DEFAULT ''"),
    ("pdf_error", "TEXT DEFAULT ''"),
)


def ensure_resume_tables(conn) -> None:
    conn.executescript(RESUME_DDL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(resume_documents)")}
    for name, ddl in _RESUME_DOCUMENT_MIGRATIONS:
        if name not in cols:
            conn.execute(f"ALTER TABLE resume_documents ADD COLUMN {name} {ddl}")


def _rel(path: Path) -> str:
    """项目内相对路径（posix 风格），避免写死本机绝对路径。"""
    return path.resolve().relative_to(ROOT.resolve()).as_posix()


def abs_path(rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (ROOT / p)


def _suffix(filename: str) -> str:
    return ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ".docx"


def stage_resume_file(filename: str, data: bytes) -> Path:
    """上传文件先落 _pending 暂存区；画像任务成功后提交归档（失败不产生学生记录）。"""
    pending = RESUME_DIR / PENDING_DIR_NAME
    pending.mkdir(parents=True, exist_ok=True)
    path = pending / f"{uuid.uuid4().hex}{_suffix(filename)}"
    path.write_bytes(data)
    return path


def commit_resume_upload(student_id: int, staged_path: Path, file_name: str, text: str) -> int:
    """把暂存文件移入学生目录并登记 resume_uploads，返回 upload_id。"""
    student_dir = RESUME_DIR / str(int(student_id))
    student_dir.mkdir(parents=True, exist_ok=True)
    final_path = student_dir / f"resume_{uuid.uuid4().hex}{_suffix(file_name)}"
    shutil.move(str(staged_path), str(final_path))
    payload = json.dumps({"text": text}, ensure_ascii=False)
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        cur = conn.execute(
            "INSERT INTO resume_uploads (student_id, file_name, file_path, text_json) VALUES (?, ?, ?, ?)",
            (int(student_id), file_name, _rel(final_path), payload),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def upload_text(row: dict) -> str:
    """从 resume_uploads 行取解析文本（兼容 JSON 包装与纯文本）。"""
    raw = row.get("text_json") or ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("text") or "")
        if isinstance(data, str):
            return data
    except (ValueError, TypeError):
        pass
    return str(raw)


def latest_upload(student_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        row = conn.execute(
            "SELECT id, student_id, file_name, file_path, text_json, created_at"
            " FROM resume_uploads WHERE student_id = ? ORDER BY id DESC LIMIT 1",
            (int(student_id),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_resume_document(
    student_id: int,
    job_code: str,
    template_id: str,
    source_upload_id: int,
    output_path: Path,
    diff: dict,
    *,
    pdf_path: Path | None = None,
    pdf_status: str = "",
    pdf_error: str = "",
) -> int:
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        cur = conn.execute(
            "INSERT INTO resume_documents"
            " (student_id, job_code, template_id, source_upload_id, output_path, diff_json,"
            "  pdf_path, pdf_status, pdf_error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(student_id), job_code, template_id, int(source_upload_id or 0),
                _rel(output_path), json.dumps(diff, ensure_ascii=False),
                _rel(pdf_path) if pdf_path else "", pdf_status or "", str(pdf_error or "")[:300],
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def update_resume_document_pdf(
    doc_id: int,
    pdf_path: Path | None,
    pdf_status: str,
    pdf_error: str = "",
) -> dict | None:
    """更新优化文档的 PDF 生成状态（重试生成后回写）。"""
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        cur = conn.execute(
            "UPDATE resume_documents SET pdf_path = ?, pdf_status = ?, pdf_error = ? WHERE id = ?",
            (
                _rel(pdf_path) if pdf_path else "",
                pdf_status or "",
                str(pdf_error or "")[:300],
                int(doc_id),
            ),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_resume_document(doc_id)


def _pdf_state(row: dict) -> dict:
    """统一 PDF 状态口径：旧文档无字段时视为未生成。"""
    pdf_path = row.get("pdf_path") or ""
    available = bool(pdf_path) and abs_path(pdf_path).exists()
    status = row.get("pdf_status") or ("ready" if available else "none")
    return {
        "pdf_status": status,
        "pdf_available": available,
        "pdf_error": row.get("pdf_error") or "",
    }


def _diff_counts(diff: dict) -> dict:
    return {
        "changes": len(diff.get("changes") or []),
        "rejected": len(diff.get("rejected") or []),
        "suggestions": len(diff.get("suggestions") or []),
    }


def list_resume_documents(student_id: int) -> list[dict]:
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        rows = conn.execute(
            "SELECT d.id, d.student_id, d.job_code, d.template_id, d.source_upload_id,"
            " d.output_path, d.diff_json, d.pdf_path, d.pdf_status, d.pdf_error, d.created_at,"
            " j.职位名称, j.公司全称"
            " FROM resume_documents d LEFT JOIN jobs j ON j.职位编码 = d.job_code"
            " WHERE d.student_id = ? ORDER BY d.id DESC",
            (int(student_id),),
        ).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        try:
            diff = json.loads(r["diff_json"] or "{}")
        except ValueError:
            diff = {}
        items.append({
            "id": r["id"],
            "student_id": r["student_id"],
            "job_code": r["job_code"],
            "职位名称": r["职位名称"] or r["job_code"],
            "公司全称": r["公司全称"] or "",
            "template_id": r["template_id"],
            "created_at": r["created_at"],
            **_diff_counts(diff),
            **_pdf_state(dict(r)),
        })
    return items


def get_resume_document(doc_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        row = conn.execute(
            "SELECT d.id, d.student_id, d.job_code, d.template_id, d.source_upload_id,"
            " d.output_path, d.diff_json, d.pdf_path, d.pdf_status, d.pdf_error, d.created_at,"
            " j.职位名称, j.公司全称, j.薪资范围"
            " FROM resume_documents d LEFT JOIN jobs j ON j.职位编码 = d.job_code WHERE d.id = ?",
            (int(doc_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    data = dict(row)
    try:
        diff = json.loads(data.pop("diff_json") or "{}")
    except ValueError:
        diff = {}
    data["diff"] = diff
    data["职位名称"] = data.get("职位名称") or data["job_code"]
    data["公司全称"] = data.get("公司全称") or ""
    data.update(_pdf_state(data))
    return data


def update_suggestion_state(doc_id: int, index: int, status: str) -> dict | None:
    """记录待确认建议的处理状态（accepted / ignored），持久化在 diff_json。"""
    from datetime import datetime

    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        row = conn.execute(
            "SELECT diff_json FROM resume_documents WHERE id = ?", (int(doc_id),)
        ).fetchone()
        if row is None:
            return None
        try:
            diff = json.loads(row["diff_json"] or "{}")
        except ValueError:
            diff = {}
        states = diff.get("suggestion_states")
        if not isinstance(states, dict):
            states = {}
        states[str(int(index))] = {
            "status": status,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        diff["suggestion_states"] = states
        conn.execute(
            "UPDATE resume_documents SET diff_json = ? WHERE id = ?",
            (json.dumps(diff, ensure_ascii=False), int(doc_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return get_resume_document(doc_id)


def delete_resume_by_student(student_id: int) -> None:
    """删除学生时级联清理简历两张表与该学生全部简历文件。"""
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        conn.execute("DELETE FROM resume_documents WHERE student_id = ?", (int(student_id),))
        conn.execute("DELETE FROM resume_uploads WHERE student_id = ?", (int(student_id),))
        conn.commit()
    finally:
        conn.close()
    shutil.rmtree(RESUME_DIR / str(int(student_id)), ignore_errors=True)
