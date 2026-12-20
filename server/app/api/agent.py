# -*- coding: utf-8 -*-
"""Agent API（前端形态改造批次 2）：chat / confirm / 会话历史 / 会话列表 / 删除。

chat 与 confirm 均返回 SSE 流（sse-starlette EventSourceResponse），
事件由 services.agent.drive_session 生成器产出。
"""

import json

from fastapi import APIRouter, Depends, HTTPException
from sse_starlette.sse import EventSourceResponse

from server.app.core.auth import get_optional_user
from server.app.core.db import ensure_agent_tables, get_conn
from server.app.core.ownership import assert_student_access
from server.app.models.agent import ChatRequest, ConfirmRequest, SessionRenameRequest
from server.app.services.agent import drive_session

router = APIRouter(prefix="/api/agent", tags=["agent"])

TITLE_MAX_LEN = 20
CUSTOM_TITLE_MAX_LEN = 40


def _truncate_title(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return "空会话"
    return text[:TITLE_MAX_LEN] + ("…" if len(text) > TITLE_MAX_LEN else "")


def _clean_custom_title(text: str) -> str:
    return " ".join((text or "").split())


def _display_title(first_user: str, custom_title: str) -> str:
    """默认用首条用户消息作标题；自定义标题非空时优先。"""
    clean = _clean_custom_title(custom_title)
    return clean or _truncate_title(first_user)


def _session_display_title(session_id: int) -> str:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        row = conn.execute(
            "SELECT s.title,"
            " (SELECT content FROM agent_messages m WHERE m.session_id = s.id AND m.role = 'user'"
            "  ORDER BY m.id LIMIT 1) AS first_user"
            " FROM agent_sessions s WHERE s.id = ?",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return ""
    return _display_title(row["first_user"], row["title"])


def _new_session(student_id: int | None) -> int:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        cur = conn.execute(
            "INSERT INTO agent_sessions (student_id, status) VALUES (?, 'running')",
            (student_id,),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _add_user_message(session_id: int, content: str) -> None:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        conn.execute(
            "INSERT INTO agent_messages (session_id, role, content) VALUES (?, 'user', ?)",
            (session_id, content),
        )
        conn.commit()
    finally:
        conn.close()


def _sse_stream(gen, session_id: int, title: str = ""):
    """drive_session 事件 dict → sse-starlette 兼容格式。

    裸 dict 的 "type" 键与 ServerSentEvent kwargs 冲突（3.x 会 TypeError），
    显式拆为 event=事件类型、data=完整事件 JSON。
    首事件回传 session_id：新会话时前端只有拿到 ID 才能写入 localStorage，
    否则刷新/重挂后会话恢复机制失效；同时回传当前对话标题，供窗口标题即时更新。
    """
    payload = {"type": "session", "session_id": session_id, "title": title}
    yield {"event": "session", "data": json.dumps(payload, ensure_ascii=False)}
    for event in gen:
        yield {"event": event.get("type", "message"), "data": json.dumps(event, ensure_ascii=False)}


@router.post("/chat")
def chat(req: ChatRequest, user: dict | None = Depends(get_optional_user)):
    """对话：session_id 为空新建会话；流式返回工作流事件。"""
    if req.session_id:
        session = _get_session(req.session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"会话不存在：{req.session_id}")
        _assert_session_owner(session, req.student_id, user)
        session_id = req.session_id
        if session["status"] == "awaiting_confirm":
            raise HTTPException(status_code=409, detail="当前会话有待确认的操作，请先确认或取消后再继续")
    else:
        if req.student_id is not None:
            assert_student_access(req.student_id, user)
        session_id = _new_session(req.student_id)
    _add_user_message(session_id, req.message)
    title = _session_display_title(session_id)
    return EventSourceResponse(_sse_stream(drive_session(session_id), session_id, title), ping=15)


@router.post("/confirm")
def confirm(req: ConfirmRequest, user: dict | None = Depends(get_optional_user)):
    """确认/取消挂起的写操作并恢复循环。"""
    session = _get_session(req.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"会话不存在：{req.session_id}")
    _assert_session_owner(session, req.student_id, user)
    if session["status"] != "awaiting_confirm":
        raise HTTPException(status_code=409, detail=f"会话无待确认操作（当前状态：{session['status']}）")
    if req.note:
        _add_user_message(req.session_id, f"[用户备注] {req.note}")
    title = _session_display_title(req.session_id)
    return EventSourceResponse(
        _sse_stream(
            drive_session(req.session_id, approved_pending=req.approved, reject_note=req.note),
            req.session_id,
            title,
        ),
        ping=15,
    )


def _assert_session_owner(session: dict, student_id: int | None, user: dict | None = None) -> None:
    """会话归属校验：请求 student_id 需与会话一致，且会话所属学生须属于当前登录用户。"""
    owner = session.get("student_id")
    if owner is None:
        return
    if student_id is None:
        raise HTTPException(status_code=400, detail="缺少 student_id，无法校验会话归属")
    if int(owner) != int(student_id):
        raise HTTPException(status_code=403, detail="会话不属于当前学生，禁止访问")
    assert_student_access(int(owner), user)


def _get_session(session_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        row = conn.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


@router.get("/session/{session_id}")
def session_history(
    session_id: int,
    student_id: int | None = None,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """会话恢复：状态 + 全部消息（前端刷新后重放）；带归属校验。"""
    session = _get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"会话不存在：{session_id}")
    _assert_session_owner(session, student_id, user)
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT role, content, tool_name, tool_args, tool_result FROM agent_messages"
            " WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    messages = []
    for r in rows:
        item = {"role": r["role"], "content": r["content"]}
        if r["role"] == "assistant" and r["tool_args"]:
            item["tool_calls"] = json.loads(r["tool_args"])
        if r["role"] == "tool":
            tj = json.loads(r["tool_result"] or "{}")
            item["tool_name"] = r["tool_name"]
            item["payload"] = tj.get("content", "")
        messages.append(item)
    first_user = next((r["content"] for r in rows if r["role"] == "user"), "")
    data = {"session": session, "messages": messages, "title": _display_title(first_user, session.get("title"))}
    # 挂起确认操作快照：前端重放历史时恢复确认卡（免去找不到入口的死路）
    if session["status"] == "awaiting_confirm" and session.get("pending_tool"):
        from server.app.services.agent_tools import TOOLS_BY_NAME

        spec = TOOLS_BY_NAME.get(session["pending_tool"])
        try:
            pending = json.loads(session.get("pending_args") or "{}")
            pending_args = json.loads(pending.get("arguments") or "{}")
        except json.JSONDecodeError:
            pending_args = {}
        data["pending"] = {
            "tool": session["pending_tool"],
            "arguments": pending_args,
            "描述": spec.effective_description if spec else "",
        }
    return data


def list_sessions(student_id: int) -> list[dict]:
    """学生会话列表（历史会话区）：标题优先自定义标题，否则取首条用户消息截断，按最后活跃倒序。"""
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        rows = conn.execute(
            "SELECT s.id, s.status, s.title AS custom_title, s.created_at, s.updated_at,"
            " (SELECT COUNT(*) FROM agent_messages m WHERE m.session_id = s.id) AS message_count,"
            " (SELECT content FROM agent_messages m WHERE m.session_id = s.id AND m.role = 'user'"
            "   ORDER BY m.id LIMIT 1) AS first_user,"
            " COALESCE((SELECT MAX(m.created_at) FROM agent_messages m WHERE m.session_id = s.id),"
            "  s.created_at) AS last_active_at"
            " FROM agent_sessions s WHERE s.student_id = ?"
            " ORDER BY last_active_at DESC, s.id DESC",
            (student_id,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": r["id"],
            "status": r["status"],
            "title": _display_title(r["first_user"], r["custom_title"]),
            "created_at": r["created_at"],
            "last_active_at": r["last_active_at"],
            "message_count": r["message_count"],
        }
        for r in rows
    ]


@router.get("/sessions")
def sessions_list(student_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    """历史会话列表（侧边栏）：student_id 必填，仅返回该学生的会话。"""
    if student_id <= 0:
        raise HTTPException(status_code=400, detail=f"student_id 非法：{student_id}")
    assert_student_access(student_id, user)
    return {"items": list_sessions(student_id)}


@router.patch("/sessions/{session_id}")
def session_rename(
    session_id: int,
    req: SessionRenameRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """自定义会话标题（title 为空恢复默认首条用户消息）；校验会话归属。"""
    if req.student_id <= 0:
        raise HTTPException(status_code=400, detail=f"student_id 非法：{req.student_id}")
    session = _get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"会话不存在：{session_id}")
    if session["student_id"] != req.student_id:
        raise HTTPException(status_code=403, detail="会话不属于该学生，禁止修改")
    if session["student_id"] is not None:
        assert_student_access(int(session["student_id"]), user)
    title = _clean_custom_title(req.title)
    if len(title) > CUSTOM_TITLE_MAX_LEN:
        raise HTTPException(status_code=400, detail=f"标题不能超过 {CUSTOM_TITLE_MAX_LEN} 个字")
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        conn.execute("UPDATE agent_sessions SET title = ? WHERE id = ?", (title, session_id))
        conn.commit()
    finally:
        conn.close()
    return {"id": session_id, "title": _session_display_title(session_id), "custom_title": title}


@router.delete("/sessions/{session_id}")
def sessions_delete(
    session_id: int,
    student_id: int,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """删除会话（硬删级联消息）：实体校验会话归属。

    不拦截 running 状态：前端 abort SSE 后生成器以 GeneratorExit 退出，
    不会走 except Exception 翻转状态，中断的会话会永远停留在 running；
    若禁止删除则此类会话无法清理。中断后残余消息写入只会产生孤儿行，
    对所有按 session_id 过滤的查询不可见，可接受。
    """
    if student_id <= 0:
        raise HTTPException(status_code=400, detail=f"student_id 非法：{student_id}")
    session = _get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"会话不存在：{session_id}")
    if session["student_id"] != student_id:
        raise HTTPException(status_code=403, detail="会话不属于该学生，禁止删除")
    if session["student_id"] is not None:
        assert_student_access(int(session["student_id"]), user)
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        conn.execute("DELETE FROM agent_messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
        conn.commit()
    finally:
        conn.close()
    return {"deleted": session_id}
