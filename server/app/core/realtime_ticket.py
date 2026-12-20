# -*- coding: utf-8 -*-
"""实时语音短期票据：HMAC-SHA256 签发与校验（绑定会话/学生/过期时间，一次性使用）。

密钥来自后端环境变量 APP_SECRET；未配置时使用进程内临时密钥（重启后旧票据失效），
并明确打印提示，不做无提示的静默行为。前端只接触短期 ticket，不接触任何第三方 Key。
"""

import base64
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time

from server.app.core.config import get_env

TICKET_TTL_SECONDS = 60
_USED_CAP = 4096

_ephemeral_secret: str | None = None
_ephemeral_logged = False
_used: dict[str, float] = {}
_used_lock = threading.Lock()


class TicketError(ValueError):
    """票据无效（签名错误/过期/重放/字段缺失）。"""


def _secret() -> bytes:
    global _ephemeral_secret, _ephemeral_logged
    secret = get_env("APP_SECRET")
    if secret:
        return secret.encode("utf-8")
    if _ephemeral_secret is None:
        _ephemeral_secret = secrets.token_urlsafe(32)
        if not _ephemeral_logged:
            _ephemeral_logged = True
            print(
                "[security] 未配置 APP_SECRET，使用进程内临时密钥签发实时语音票据（重启后旧票据失效）",
                file=sys.stderr,
            )
    return _ephemeral_secret.encode("utf-8")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _prune(now: float) -> None:
    if len(_used) <= _USED_CAP:
        # 仍做一次轻量过期清理，避免长时间运行后无限堆积
        if len(_used) < 256:
            return
    expired = [k for k, exp in _used.items() if exp <= now]
    for k in expired:
        _used.pop(k, None)


def issue_ticket(
    session_id: int,
    student_id: int,
    *,
    engine: str = "cascaded",
    feedback: bool = True,
    ttl: int = TICKET_TTL_SECONDS,
    now: float | None = None,
) -> str:
    """签发短期票据：payload 绑定会话、学生、引擎、反馈开关与过期时间。"""
    issued = time.time() if now is None else float(now)
    claims = {
        "sid": int(session_id),
        "uid": int(student_id),
        "eng": str(engine or "cascaded"),
        "fb": bool(feedback),
        "exp": issued + int(ttl),
        "jti": secrets.token_urlsafe(12),
    }
    body = _b64e(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_ticket(ticket: str, *, now: float | None = None) -> dict:
    """校验票据签名/有效期/一次性使用，返回 claims；失败抛 TicketError。"""
    token = (ticket or "").strip()
    if not token or token.count(".") != 1:
        raise TicketError("票据格式无效")
    body, sig = token.split(".", 1)
    expected = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise TicketError("票据签名校验失败")
    try:
        claims = json.loads(_b64d(body).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise TicketError("票据内容无法解析") from exc
    if not isinstance(claims, dict):
        raise TicketError("票据内容无效")
    try:
        sid = int(claims["sid"])
        uid = int(claims["uid"])
        exp = float(claims["exp"])
        jti = str(claims["jti"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TicketError("票据字段缺失") from exc
    current = time.time() if now is None else float(now)
    if exp <= current:
        raise TicketError("票据已过期，请重新进入通话")
    with _used_lock:
        _prune(current)
        if jti in _used:
            raise TicketError("票据已使用，请重新进入通话")
        _used[jti] = exp
    return {
        "sid": sid,
        "uid": uid,
        "eng": str(claims.get("eng") or "cascaded"),
        "fb": bool(claims.get("fb", True)),
        "exp": exp,
        "jti": jti,
    }


def reset_used_tickets() -> None:
    """测试辅助：清空已使用票据登记表。"""
    with _used_lock:
        _used.clear()
