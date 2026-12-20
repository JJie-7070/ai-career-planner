# -*- coding: utf-8 -*-
"""P2-1 回归：最小用户体系（注册/登录/令牌/学生归属隔离）。"""

import pytest
from fastapi.testclient import TestClient

from server.app.core.auth import (
    create_access_token,
    hash_password,
    verify_access_token,
    verify_password,
)
from server.app.core.db import get_conn


class TestPasswordAndToken:
    def test_password_hash_roundtrip(self):
        stored = hash_password("secret123")
        assert "secret123" not in stored
        assert verify_password("secret123", stored) is True
        assert verify_password("wrong", stored) is False
        assert verify_password("secret123", "bad-format") is False

    def test_token_roundtrip_and_expiry(self):
        token = create_access_token(7, "alice")
        claims = verify_access_token(token)
        assert claims["uid"] == 7 and claims["username"] == "alice"
        expired = create_access_token(7, "alice", ttl=1, now=1)
        assert verify_access_token(expired) is None
        assert verify_access_token(token + "x") is None
        assert verify_access_token("not-a-token") is None


class TestAuthApi:
    def _client(self):
        from server.app.main import app

        return TestClient(app)

    def test_register_login_me(self):
        client = self._client()
        r = client.post("/api/auth/register", json={"username": "alice", "password": "secret123"})
        assert r.status_code == 200
        data = r.json()
        assert data["user"]["username"] == "alice" and data["token"]
        token = data["token"]

        # 重复注册拒绝
        r2 = client.post("/api/auth/register", json={"username": "alice", "password": "secret123"})
        assert r2.status_code == 400

        # 登录成功与失败
        login = client.post("/api/auth/login", json={"username": "alice", "password": "secret123"})
        assert login.status_code == 200 and login.json()["token"]
        bad = client.post("/api/auth/login", json={"username": "alice", "password": "wrong999"})
        assert bad.status_code == 401

        # me 需要令牌
        assert client.get("/api/auth/me").status_code == 401
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200 and me.json()["username"] == "alice"
        assert client.get("/api/auth/me", headers={"Authorization": "Bearer bad"}).status_code == 401

    def test_username_validation(self):
        client = self._client()
        r = client.post("/api/auth/register", json={"username": "a", "password": "secret123"})
        assert r.status_code == 422


class TestStudentOwnership:
    @pytest.fixture()
    def seeded_students(self):
        conn = get_conn()
        try:
            conn.execute("ALTER TABLE students ADD COLUMN user_id INTEGER DEFAULT NULL")
        except Exception:  # noqa: BLE001 列已存在
            pass
        conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
            " VALUES ('A学生', 'form', '{}', 70, 60, 1)"
        )
        a_id = conn.execute("SELECT MAX(id) FROM students").fetchone()[0]
        conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
            " VALUES ('B学生', 'form', '{}', 70, 60, 2)"
        )
        b_id = conn.execute("SELECT MAX(id) FROM students").fetchone()[0]
        conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('历史学生', 'form', '{}', 70, 60)"
        )
        legacy_id = conn.execute("SELECT MAX(id) FROM students").fetchone()[0]
        conn.commit()
        conn.close()
        return {"a": a_id, "b": b_id, "legacy": legacy_id}

    def test_list_isolated_by_user(self, seeded_students):
        from server.app.api.students import list_students

        items_a = list_students(None, {"uid": 1, "username": "u1"})["items"]
        assert {i["student_id"] for i in items_a} == {seeded_students["a"]}
        # 匿名列表只展示未绑定历史档案，不暴露已绑定用户的档案元数据
        items_anon = list_students(None, None)["items"]
        assert {i["student_id"] for i in items_anon} == {seeded_students["legacy"]}

    def test_optional_auth_treats_invalid_token_as_anonymous(self):
        """失效/非法令牌不阻塞可选登录接口，按匿名处理。"""
        from fastapi.testclient import TestClient

        from server.app.main import app

        client = TestClient(app)
        r = client.get("/api/students", headers={"Authorization": "Bearer invalid.token"})
        assert r.status_code == 200
        assert client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.token"}).status_code == 401

    def test_get_and_delete_cross_user_forbidden(self, seeded_students):
        from server.app.api.students import delete_student, get_student

        other = {"uid": 2, "username": "u2"}
        with pytest.raises(Exception) as exc:
            get_student(seeded_students["a"], other)
        assert "不属于" in str(exc.value)
        with pytest.raises(Exception) as exc:
            delete_student(seeded_students["a"], other)
        assert "不属于" in str(exc.value)

        # 本人可访问
        data = get_student(seeded_students["a"], {"uid": 1, "username": "u1"})
        assert data["student_id"] == seeded_students["a"]
        # 未登录不能访问已绑定档案，但可访问历史未绑定档案
        with pytest.raises(Exception):
            get_student(seeded_students["a"], None)
        assert get_student(seeded_students["legacy"], None)["name"] == "历史学生"
