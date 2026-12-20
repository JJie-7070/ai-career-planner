# -*- coding: utf-8 -*-
"""实时语音面试 WebSocket 入口：校验短期票据后交由 RealtimeCall 编排。"""

import json
import sys
from contextlib import suppress

from fastapi import APIRouter, Query, WebSocket
from starlette.websockets import WebSocketState

from server.app.core.realtime_ticket import TicketError, verify_ticket
from server.app.services.interview_realtime import RealtimeCall

router = APIRouter(tags=["interview-realtime"])


async def _reject(ws: WebSocket, message: str) -> None:
    with suppress(Exception):
        await ws.send_text(
            json.dumps(
                {"event": "error", "code": "invalid_ticket", "message": message, "recoverable": False, "fallback": ""},
                ensure_ascii=False,
            )
        )
        await ws.close(code=4401)


@router.websocket("/api/interview/sessions/{session_id}/stream")
async def interview_stream(
    ws: WebSocket,
    session_id: int,
    ticket: str = Query(""),
    engine: str = Query("cascaded"),
) -> None:
    await ws.accept()
    try:
        claims = verify_ticket(ticket)
    except TicketError as exc:
        await _reject(ws, str(exc))
        return
    if int(claims["sid"]) != int(session_id):
        await _reject(ws, "票据与面试会话不匹配")
        return
    call_engine = claims.get("eng") or engine or "cascaded"
    call = RealtimeCall(
        ws,
        session_id,
        int(claims["uid"]),
        engine=call_engine,
        want_feedback=bool(claims.get("fb", True)),
    )
    try:
        await call.run()
    except Exception as exc:  # noqa: BLE001 连接层异常统一收尾，不泄露内部细节
        print(f"[realtime] 会话异常：{type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
    finally:
        if ws.client_state == WebSocketState.CONNECTED:
            with suppress(Exception):
                await ws.close()
