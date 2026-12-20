# -*- coding: utf-8 -*-
"""审查修复回归：配置裁剪、迁移状态、观测窗口、嵌入复用与统一归属隔离。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server.app.core import config
from server.app.core.db import get_conn
from server.tests.test_report import _sample_match, _sample_report


class TestConfigStrictOrder:
    def test_order_trims_fallback_chain(self, monkeypatch):
        monkeypatch.delenv("LLM_PROVIDERS_JSON", raising=False)
        monkeypatch.setenv("LLM_PROVIDER_ORDER", "deepseek")
        names = [p["name"] for p in config.load_llm_providers()]
        assert names == ["deepseek"]

    def test_unknown_names_ignored_and_empty_order_falls_back(self, monkeypatch):
        monkeypatch.delenv("LLM_PROVIDERS_JSON", raising=False)
        monkeypatch.setenv("LLM_PROVIDER_ORDER", "unknown,deepseek")
        assert [p["name"] for p in config.load_llm_providers()] == ["deepseek"]
        monkeypatch.setenv("LLM_PROVIDER_ORDER", "unknown")
        names = [p["name"] for p in config.load_llm_providers()]
        assert names == ["deepseek", "dashscope"]


class TestMigrateStatus:
    def test_status_missing_db_does_not_create_file(self, tmp_path):
        root = Path(__file__).resolve().parents[2]
        missing = tmp_path / "missing.db"
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "migrate_db.py"), "--status", "--db", str(missing)],
            capture_output=True,
            text=True,
            cwd=str(root),
        )
        assert proc.returncode != 0
        assert not missing.exists()
        assert "数据库不存在" in (proc.stderr + proc.stdout)


class TestEmbedClientReuse:
    def test_batches_share_one_client_and_close(self, monkeypatch):
        from server.app.rag import embedder

        created = []

        class _Resp:
            def __init__(self, texts):
                self._texts = texts

            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "data": [{"index": i, "embedding": [float(len(t)), 1.0]} for i, t in enumerate(self._texts)],
                    "usage": {"total_tokens": len(self._texts) * 2},
                }

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                self.closed = False
                self.calls = 0
                created.append(self)

            def post(self, url, headers=None, json=None, timeout=None):
                self.calls += 1
                return _Resp(json["input"])

            def close(self):
                self.closed = True

        monkeypatch.setenv("EMBED_PROVIDER", "dashscope")
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
        monkeypatch.setattr(embedder.httpx, "Client", _FakeClient)

        vectors, meta = embedder.embed_texts(["x"] * 25)
        assert len(vectors) == 25 and meta["calls"] == 3
        assert len(created) == 1  # 三批共用同一个客户端
        assert created[0].calls == 3 and created[0].closed is True


@pytest.fixture()
def api_env():
    """准备两个登录用户、各自绑定档案与未绑定历史档案。"""
    from server.app.main import app

    client = TestClient(app)
    alice = client.post("/api/auth/register", json={"username": "alice1", "password": "secret123"}).json()
    bob = client.post("/api/auth/register", json={"username": "bob1", "password": "secret123"}).json()
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
            " VALUES ('Alice学生', 'form', '{}', 70, 60, ?)",
            (alice["user"]["id"],),
        )
        alice_sid = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
            " VALUES ('Bob学生', 'form', '{}', 70, 60, ?)",
            (bob["user"]["id"],),
        )
        bob_sid = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('历史学生', 'form', '{}', 70, 60)"
        )
        legacy_sid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述) VALUES ('Java 开发', '测试公司', 'J1', 'x')"
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "client": client,
        "alice": alice,
        "bob": bob,
        "alice_sid": alice_sid,
        "bob_sid": bob_sid,
        "legacy_sid": legacy_sid,
        "alice_h": {"Authorization": f"Bearer {alice['token']}"},
        "bob_h": {"Authorization": f"Bearer {bob['token']}"},
    }


class TestOwnershipIsolation:
    def test_student_list_visibility(self, api_env):
        c = api_env["client"]
        items = c.get("/api/students").json()["items"]
        ids = {i["student_id"] for i in items}
        assert api_env["legacy_sid"] in ids
        assert api_env["alice_sid"] not in ids and api_env["bob_sid"] not in ids
        alice_items = c.get("/api/students", headers=api_env["alice_h"]).json()["items"]
        assert {i["student_id"] for i in alice_items} == {api_env["alice_sid"]}

    def test_report_endpoints_isolated(self, api_env):
        from server.app.services.report import save_report, update_report

        c = api_env["client"]
        rid = save_report(api_env["alice_sid"], "J1", _sample_report(), {"complete": True, "缺失项": []})
        update_report(rid, {"学生概况": "Alice 的报告更新内容。"})

        assert c.get(f"/api/reports/{rid}").status_code == 403
        assert c.get(f"/api/reports/{rid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/reports/{rid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/reports?student_id={api_env['alice_sid']}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/reports?student_id={api_env['alice_sid']}", headers=api_env["alice_h"]).status_code == 200

        # 未指定 student_id 时按访问者可见范围过滤
        anon_ids = {i["id"] for i in c.get("/api/reports").json()["items"]}
        assert rid not in anon_ids
        alice_ids = {i["id"] for i in c.get("/api/reports", headers=api_env["alice_h"]).json()["items"]}
        assert rid in alice_ids

        assert c.get(f"/api/reports/{rid}/versions", headers=api_env["bob_h"]).status_code == 403
        listed = c.get(f"/api/reports/{rid}/versions", headers=api_env["alice_h"])
        assert listed.status_code == 200 and len(listed.json()["items"]) == 1
        vid = listed.json()["items"][0]["id"]
        assert c.get(f"/api/reports/{rid}/compare?version_id={vid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/reports/{rid}/compare?version_id={vid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/reports/{rid}/export", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/reports/{rid}/export", headers=api_env["alice_h"]).status_code == 200

    def test_plan_endpoints_isolated(self, api_env):
        from server.app.core.db import ensure_learning_tables

        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours)"
                " VALUES (?, 'J1', 'Alice 计划', 8)",
                (api_env["alice_sid"],),
            )
            pid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        c = api_env["client"]
        assert c.get(f"/api/plans?student_id={api_env['alice_sid']}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/plans?student_id={api_env['alice_sid']}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/plans/{pid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/plans/{pid}", headers=api_env["alice_h"]).status_code == 200
        assert c.delete(f"/api/plans/{pid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/plans/{pid}", headers=api_env["alice_h"]).status_code == 200

    def test_match_endpoints_isolated(self, api_env):
        from server.app.services.match_store import save_match_result

        conn = get_conn()
        try:
            record_id = save_match_result(conn, api_env["alice_sid"], "J1", "single", _sample_match())
        finally:
            conn.close()
        c = api_env["client"]
        sid = api_env["alice_sid"]
        assert c.post("/api/match", json={"student_id": sid, "job_code": "J1"}).status_code == 403
        assert c.post("/api/match", json={"student_id": sid, "job_code": "J1"}, headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/match/history?student_id={sid}").status_code == 403
        assert c.get(f"/api/match/history?student_id={sid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/match/history?student_id={sid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/match/history/export.csv?student_id={sid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/match/history/export.csv?student_id={sid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/match/history/{record_id}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/match/history/{record_id}", headers=api_env["alice_h"]).status_code == 200

    def test_interview_resume_advice_isolated(self, api_env):
        from server.app.services.interview import ensure_interview_tables
        from server.app.services.resume_store import ensure_resume_tables
        from server.app.services.task_runner import ensure_tasks_table

        conn = get_conn()
        try:
            ensure_interview_tables(conn)
            cur = conn.execute(
                "INSERT INTO interview_sessions (student_id, job_code, mode, status)"
                " VALUES (?, 'J1', 'technical', 'in_progress')",
                (api_env["alice_sid"],),
            )
            interview_id = int(cur.lastrowid)
            ensure_resume_tables(conn)
            ensure_tasks_table(conn)
            conn.commit()
        finally:
            conn.close()
        c = api_env["client"]
        sid = api_env["alice_sid"]
        for headers in ({}, api_env["bob_h"]):
            assert c.get(f"/api/interview/sessions?student_id={sid}", headers=headers).status_code == 403
            assert c.get(f"/api/interview/sessions/{interview_id}?student_id={sid}", headers=headers).status_code == 403
            assert c.get(f"/api/interview/trends?student_id={sid}", headers=headers).status_code == 403
            assert c.get(f"/api/resumes/overview?student_id={sid}", headers=headers).status_code == 403
            assert c.get(f"/api/resumes/documents?student_id={sid}", headers=headers).status_code == 403
            assert c.post("/api/advice/resume", json={"student_id": sid, "job_code": "J1"}, headers=headers).status_code == 403
            assert c.post("/api/advice/interview", json={"student_id": sid, "job_code": "J1"}, headers=headers).status_code == 403
        assert c.get(f"/api/interview/sessions?student_id={sid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/interview/trends?student_id={sid}", headers=api_env["alice_h"]).status_code == 200
        assert c.get(f"/api/resumes/overview?student_id={sid}", headers=api_env["alice_h"]).status_code == 200

        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO tasks (type, status, payload_json, result_json)"
                " VALUES ('interview_prep', 'done', ?, '{}')",
                (json.dumps({"student_id": sid, "job_code": "J1"}),),
            )
            task_id = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        assert c.get(f"/api/advice/interview/{task_id}/cheatsheet", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/advice/interview/{task_id}/cheatsheet", headers=api_env["alice_h"]).status_code == 200

    def test_agent_session_isolated(self, api_env):
        from server.app.api.agent import _new_session

        sid = api_env["alice_sid"]
        session_id = _new_session(sid)
        c = api_env["client"]
        assert c.get(f"/api/agent/session/{session_id}?student_id={sid}").status_code == 403
        assert c.get(
            f"/api/agent/session/{session_id}?student_id={sid}", headers=api_env["bob_h"]
        ).status_code == 403
        assert c.get(
            f"/api/agent/session/{session_id}?student_id={sid}", headers=api_env["alice_h"]
        ).status_code == 200
        assert c.get(f"/api/agent/sessions?student_id={sid}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/agent/sessions?student_id={sid}", headers=api_env["alice_h"]).status_code == 200
        assert c.post(
            "/api/agent/chat", json={"student_id": sid, "message": "你好"}, headers=api_env["bob_h"]
        ).status_code == 403

    def test_task_and_matrix_isolated(self, api_env):
        from server.app.core.db import ensure_match_results_table, ensure_tasks_table

        sid = api_env["alice_sid"]
        conn = get_conn()
        try:
            ensure_tasks_table(conn)
            cur = conn.execute(
                "INSERT INTO tasks (type, status, payload_json, result_json)"
                " VALUES ('student_profile', 'done', ?, '{}')",
                (json.dumps({"student_id": sid, "user_id": api_env["alice"]["user"]["id"]}),),
            )
            task_id = int(cur.lastrowid)
            ensure_match_results_table(conn)
            conn.execute(
                "INSERT INTO match_results (student_id, job_code, source, batch_id, weights_json,"
                " result_json, total, grade) VALUES (?, 'J1', 'matrix', 'b1', '{}', '{\"总分\":80}', 80, 'B')",
                (sid,),
            )
            conn.execute(
                "INSERT INTO match_results (student_id, job_code, source, batch_id, weights_json,"
                " result_json, total, grade) VALUES (?, 'J1', 'matrix', 'b1', '{}', '{\"总分\":70}', 70, 'C')",
                (api_env["legacy_sid"],),
            )
            conn.commit()
        finally:
            conn.close()
        c = api_env["client"]
        assert c.get(f"/api/tasks/{task_id}").status_code == 403
        assert c.get(f"/api/tasks/{task_id}", headers=api_env["bob_h"]).status_code == 403
        assert c.get(f"/api/tasks/{task_id}", headers=api_env["alice_h"]).status_code == 200

        anon_students = {s["student_id"] for s in c.get("/api/insights/matrix").json()["学生"]}
        assert api_env["legacy_sid"] in anon_students and sid not in anon_students
        bob_students = {
            s["student_id"]
            for s in c.get("/api/insights/matrix", headers=api_env["bob_h"]).json()["学生"]
        }
        assert sid not in bob_students
        alice_students = {
            s["student_id"]
            for s in c.get("/api/insights/matrix", headers=api_env["alice_h"]).json()["学生"]
        }
        assert sid in alice_students and api_env["bob_sid"] not in alice_students
