# -*- coding: utf-8 -*-
"""模拟面试 API（阶段 D + 升级批次）。

- POST /api/interview/sessions                         创建会话（校验学生/岗位/报告归属），生成第一题
- GET  /api/interview/sessions?student_id=             历史面试列表（含四维得分/深度/薄弱技能）
- GET  /api/interview/sessions/{id}?student_id=        会话恢复（轮次/当前题/评估/评分标准）
- POST /api/interview/sessions/{id}/answer             提交本轮回答（支持不会跳过/即时反馈）→ 追问/下一题/是否结束
- POST /api/interview/sessions/{id}/next               补生成下一题（断线恢复/失败重试）
- POST /api/interview/sessions/{id}/transcribe         语音作答转写（DashScope Paraformer，不保存音频）
- POST /api/interview/sessions/{id}/finish             结束并生成结构化评估（rubric + 原文引用 + 逐题参考）
- DELETE /api/interview/sessions/{id}                  删除单条面试记录（归属校验 + 级联删除轮次）
- GET  /api/interview/sessions/{id}/export             导出 Word 面试报告
- GET  /api/interview/realtime-capabilities            实时语音能力位
- POST /api/interview/sessions/{id}/realtime-ticket    签发短期通话票据（WebSocket 见 interview_realtime.py）
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile

from server.app.core.auth import get_optional_user
from server.app.core.ownership import assert_student_access
from server.app.core.redact import redact
from server.app.core.realtime_ticket import TICKET_TTL_SECONDS, issue_ticket
from server.app.models.interview import InterviewAnswerRequest, InterviewCreateRequest
from server.app.services import voice_provider
from server.app.services.docx_export import MEDIA_TYPE
from server.app.services.interview import (
    InterviewError,
    InterviewForbidden,
    InterviewNotFound,
    _require_owned,
    create_session,
    delete_session,
    ensure_next_question,
    finish_session,
    list_sessions,
    session_payload,
    submit_answer,
    transcribe_answer_audio,
)
from server.app.services.interview_analytics import student_interview_trends
from server.app.services.interview_export import export_interview_docx

router = APIRouter(prefix="/api/interview", tags=["interview"])


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, InterviewNotFound):
        return HTTPException(status_code=404, detail=redact(exc))
    if isinstance(exc, InterviewForbidden):
        return HTTPException(status_code=403, detail=redact(exc))
    return HTTPException(status_code=400, detail=redact(exc))


@router.post("/sessions")
def create(req: InterviewCreateRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    assert_student_access(req.student_id, user)
    try:
        return create_session(
            req.student_id, req.job_code, req.mode, req.report_id, req.difficulty
        )
    except InterviewError as exc:
        raise _http_error(exc)


@router.get("/sessions")
def list_all(
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    return {"items": list_sessions(student_id)}


@router.get("/sessions/{session_id}")
def detail(
    session_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    try:
        return session_payload(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)


@router.delete("/sessions/{session_id}")
def remove(
    session_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    try:
        return delete_session(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)


@router.get("/sessions/{session_id}/export")
def export(
    session_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> Response:
    assert_student_access(student_id, user)
    try:
        payload = session_payload(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)
    if not payload.get("evaluation"):
        raise HTTPException(status_code=400, detail="面试尚未完成评估，无法导出报告")
    content = export_interview_docx(payload)
    filename = quote(f"模拟面试报告_{payload.get('职位名称') or '岗位'}_{session_id}.docx")
    return Response(
        content=content,
        media_type=MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/sessions/{session_id}/answer")
def answer(
    session_id: int,
    req: InterviewAnswerRequest,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    try:
        return submit_answer(
            session_id,
            student_id,
            req.answer_text,
            req.duration_s,
            skipped=req.skipped,
            want_feedback=req.want_feedback,
            question_seq=req.question_seq,
        )
    except InterviewError as exc:
        raise _http_error(exc)


@router.post("/sessions/{session_id}/next")
def next_question(
    session_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    try:
        return ensure_next_question(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)


@router.post("/sessions/{session_id}/transcribe")
async def transcribe(
    session_id: int,
    student_id: int = Query(..., gt=0),
    file: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    data = await file.read()
    try:
        text = transcribe_answer_audio(session_id, student_id, file.filename or "audio.wav", data)
    except InterviewError as exc:
        raise _http_error(exc)
    return {"text": text, "audio_saved": False}


@router.post("/sessions/{session_id}/finish")
def finish(
    session_id: int,
    student_id: int = Query(..., gt=0),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    assert_student_access(student_id, user)
    try:
        return finish_session(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)


@router.get("/trends")
def trends(
    student_id: int = Query(..., gt=0),
    job_code: str | None = Query(None),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """跨场次面试趋势（P2-2）：总分序列、四维均分、薄弱技能频次。"""
    assert_student_access(student_id, user)
    return student_interview_trends(student_id, job_code)


@router.get("/realtime-capabilities")
def realtime_capabilities() -> dict:
    """实时语音通话能力位（准备页据此决定是否默认展示通话式入口）。"""
    return voice_provider.capabilities()


@router.post("/sessions/{session_id}/realtime-ticket")
def realtime_ticket(
    session_id: int,
    student_id: int = Query(..., gt=0),
    engine: str = Query("cascaded"),
    feedback: int = Query(1, ge=0, le=1),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """签发短期通话票据：绑定会话/学生/过期时间，前端不接触第三方密钥。"""
    assert_student_access(student_id, user)
    try:
        session = _require_owned(session_id, student_id)
    except InterviewError as exc:
        raise _http_error(exc)
    if session["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="面试会话已结束，无法开启实时通话")
    if engine != "cascaded":
        raise HTTPException(status_code=400, detail="暂不支持该语音引擎")
    capabilities = voice_provider.capabilities()
    token = issue_ticket(session_id, student_id, engine=engine, feedback=bool(feedback))
    ws_path = (
        f"/api/interview/sessions/{session_id}/stream"
        f"?ticket={quote(token, safe='')}&engine={quote(engine, safe='')}"
    )
    return {
        "ticket": token,
        "expires_in": TICKET_TTL_SECONDS,
        "ws_path": ws_path,
        "engine": engine,
        "capabilities": capabilities,
        "audio": {
            "input": {
                "format": "pcm_s16le",
                "sample_rate": voice_provider.ASR_SAMPLE_RATE,
                "channels": 1,
            },
            "output": {
                "format": "pcm_s16le",
                "sample_rate": voice_provider.TTS_SAMPLE_RATE,
                "channels": 1,
            },
        },
    }
