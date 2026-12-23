# -*- coding: utf-8 -*-
"""学生档案归属校验统一入口（审查修复：跨接口归属隔离）。

口径：
- 档案不存在：404；
- 已绑定 users 的档案：仅本人（令牌 uid 匹配）可访问，匿名或其他用户 403；
- 未绑定历史档案：仅匿名访问（登录用户不可见，避免历史匿名档案串入个人账号）。

可见范围查询与 assert_owner 使用同一口径：
- 登录用户：user_id = uid
- 匿名：user_id IS NULL
"""

from fastapi import HTTPException

from server.app.core.db import get_conn


def assert_owner(owner: int | None, user: dict | None) -> None:
    """按已知 owner（students.user_id）校验访问权限；未绑定档案仅匿名可访问。"""
    if not isinstance(user, dict):
        user = None
    uid = int(user.get("uid", 0)) if user and user.get("uid") else None
    if owner is None:
        if uid is not None:
            raise HTTPException(status_code=403, detail="该学生档案不属于当前登录用户，禁止访问")
        return
    if uid is None or uid != int(owner):
        raise HTTPException(status_code=403, detail="该学生档案不属于当前登录用户，禁止访问")


def fetch_student_owner(student_id: int) -> tuple[bool, int | None]:
    """返回 (档案是否存在, user_id)。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT user_id FROM students WHERE id = ?", (int(student_id),)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return False, None
    try:
        owner = row["user_id"]
    except (TypeError, IndexError):
        owner = None
    return True, owner


def assert_student_access(student_id: int, user: dict | None) -> None:
    """校验学生档案存在与归属：不存在 404；已绑定且非本人（含匿名）403。"""
    exists, owner = fetch_student_owner(student_id)
    if not exists:
        raise HTTPException(status_code=404, detail=f"学生画像不存在：{student_id}")
    assert_owner(owner, user)


def accessible_student_ids(user: dict | None) -> list[int]:
    """当前访问者可见的学生 id 列表（供无 student_id 过滤的列表/聚合接口使用）。"""
    conn = get_conn()
    try:
        if isinstance(user, dict) and user.get("uid"):
            rows = conn.execute(
                "SELECT id FROM students WHERE user_id = ?",
                (int(user["uid"]),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT id FROM students WHERE user_id IS NULL").fetchall()
    finally:
        conn.close()
    return [int(r["id"]) for r in rows]
