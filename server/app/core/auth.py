# -*- coding: utf-8 -*-
"""最小用户体系认证工具（P2-1）。

- 密码：PBKDF2-HMAC-SHA256 加盐哈希（标准库 hashlib，不引入额外依赖），不存明文；
- 令牌：HMAC-SHA256 签名短期访问令牌（payload: uid/username/exp），密钥取 APP_SECRET，
  未配置时使用进程内临时密钥（重启失效，与实时语音票据同一安全边界）；
- 依赖：get_optional_user 读取 Authorization: Bearer <token>（无令牌或令牌无效/过期
  均按匿名返回 None，避免旧令牌阻塞公开接口）；get_current_user 强制要求登录。
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Header, HTTPException

from server.app.core.config import get_env

PBKDF2_ITERATIONS = 120_000
TOKEN_TTL_SECONDS = 7 * 24 * 3600

_persistent_secret: str | None = None

AUTH_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
"""


def _secret() -> bytes:
    """签名密钥：优先 APP_SECRET；未配置时落盘到 data/.app_secret，重启后令牌仍有效。"""
    global _persistent_secret
    secret = get_env("APP_SECRET")
    if secret:
        return ("auth:" + secret).encode("utf-8")
    if _persistent_secret is None:
        from server.app.core import db as db_module

        path = db_module.DB_FILE.parent / ".app_secret"
        try:
            if path.exists():
                saved = path.read_text(encoding="utf-8").strip()
                if saved:
                    _persistent_secret = saved
            if not _persistent_secret:
                _persistent_secret = secrets.token_urlsafe(32)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(_persistent_secret, encoding="utf-8")
        except OSError:
            _persistent_secret = secrets.token_urlsafe(32)
    return ("auth:" + _persistent_secret).encode("utf-8")


def hash_password(password: str) -> str:
    """生成 PBKDF2 加盐哈希：pbkdf2_sha256$iterations$salt_hex$digest_hex。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验密码；格式异常一律返回 False（不抛错）。"""
    try:
        algo, iterations, salt_hex, digest_hex = (stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def create_access_token(
    user_id: int, username: str, *, ttl: int = TOKEN_TTL_SECONDS, now: float | None = None
) -> str:
    issued = time.time() if now is None else float(now)
    claims = {"uid": int(user_id), "username": str(username), "exp": issued + int(ttl)}
    body = _b64e(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_access_token(token: str, *, now: float | None = None) -> dict | None:
    """校验签名与有效期；任何不合法返回 None。"""
    text = (token or "").strip()
    if not text or text.count(".") != 1:
        return None
    body, sig = text.split(".", 1)
    expected = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        claims = json.loads(_b64d(body).decode("utf-8"))
        if not isinstance(claims, dict):
            return None
        uid = int(claims["uid"])
        exp = float(claims["exp"])
        username = str(claims.get("username") or "")
    except (ValueError, KeyError, TypeError):
        return None
    current = time.time() if now is None else float(now)
    if exp <= current:
        return None
    return {"uid": uid, "username": username, "exp": exp}


def _bearer_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    token = authorization.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def _extract_claims(authorization: str | None) -> dict | None:
    token = _bearer_token(authorization)
    if not token:
        return None
    return verify_access_token(token)


def get_optional_user(authorization: str | None = Header(default=None)) -> dict | None:
    """可选登录：无令牌或令牌无效/过期均按匿名处理（返回 None）。"""
    return _extract_claims(authorization)


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    """强制登录：无令牌或令牌无效均 401。"""
    user = _extract_claims(authorization)
    if user is None:
        detail = "登录已失效，请重新登录" if _bearer_token(authorization) else "请先登录"
        raise HTTPException(status_code=401, detail=detail)
    return user


def ensure_auth_tables(conn) -> None:
    """确保 users 表存在、students 表具备归属与备注列（幂等，老库自动补列）。"""
    conn.executescript(AUTH_DDL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(students)")}
    if cols and "user_id" not in cols:
        conn.execute("ALTER TABLE students ADD COLUMN user_id INTEGER DEFAULT NULL")
    if cols and "remark" not in cols:
        conn.execute("ALTER TABLE students ADD COLUMN remark TEXT DEFAULT ''")
    if cols:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_students_user ON students(user_id)")
