# -*- coding: utf-8 -*-
"""用户认证 API（P2-1 最小用户体系）。

- POST /api/auth/register  注册并返回访问令牌
- POST /api/auth/login     登录并返回访问令牌
- GET  /api/auth/me        获取当前登录用户（需 Bearer 令牌）
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server.app.core.auth import (
    create_access_token,
    ensure_auth_tables,
    get_current_user,
    hash_password,
    verify_password,
)
from server.app.core.db import db_conn

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthRequest(BaseModel):
    """注册/登录请求：用户名 3-32 位（字母数字下划线或中文），密码 6-128 位。"""

    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_\u4e00-\u9fa5]+$")
    password: str = Field(min_length=6, max_length=128)


@router.post("/register")
def register(req: AuthRequest) -> dict:
    """注册新用户：用户名唯一；返回 HMAC 访问令牌（不保存会话状态）。"""
    with db_conn() as conn:
        ensure_auth_tables(conn)
        exists = conn.execute(
            "SELECT 1 FROM users WHERE username = ?", (req.username,)
        ).fetchone()
        if exists is not None:
            raise HTTPException(status_code=400, detail="用户名已被注册")
        cur = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (req.username, hash_password(req.password)),
        )
        user_id = int(cur.lastrowid)
    token = create_access_token(user_id, req.username)
    return {"token": token, "user": {"id": user_id, "username": req.username}}


@router.post("/login")
def login(req: AuthRequest) -> dict:
    """登录：用户名或密码错误统一 401，不泄露账号是否存在。"""
    with db_conn() as conn:
        ensure_auth_tables(conn)
        row = conn.execute(
            "SELECT id, username, password_hash FROM users WHERE username = ?",
            (req.username,),
        ).fetchone()
    if row is None or not verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = create_access_token(row["id"], row["username"])
    return {"token": token, "user": {"id": row["id"], "username": row["username"]}}


@router.get("/me")
def me(user: dict = Depends(get_current_user)) -> dict:
    return {"id": user["uid"], "username": user["username"]}
