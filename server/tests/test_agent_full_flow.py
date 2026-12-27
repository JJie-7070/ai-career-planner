# -*- coding: utf-8 -*-
"""全流程工作台回归：附件建档、会话绑定、归属隔离与新增工具。"""

import io
import json

import pytest
from docx import Document
from fastapi.testclient import TestClient

from server.app.core.db import get_conn
from server.app.models.student import ProfilePatch
from server.app.services import agent as agent_mod
from server.app.services import learning_plan as lp
from server.app.services import profile_supplement
from server.app.services.agent import drive_session
from server.app.services.agent_tools import TOOLS_BY_NAME, AgentContext, ToolError, validate_args
from server.app.services.learning_resources import find_resources


def _make_docx(text: str) -> bytes:
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _fake_extract_result():
    return {
        "profile": {
            "姓名": "张三",
            "学历": "本科",
            "专业": "软件工程",
            "专业技能": ["Java：熟练掌握", "MySQL：熟悉"],
            "证书清单": [],
            "项目经历": ["校园二手平台：负责后端开发"],
            "实习经历": [],
            "维度强度": {"学习能力": "强"},
            "维度依据": {},
            "竞争力评分": 72,
            "竞争力理由": "技能与项目匹配",
            "画像依据": ["负责后端开发"],
        },
        "completeness": 80.0,
        "competitiveness": 72,
        "competitiveness_reason": "技能与项目匹配",
        "llm_meta": {},
    }


def _sync_submit(monkeypatch, module):
    def fake_submit(task_type, payload, handler=None):
        from server.app.services.task_runner import create_task, execute_task

        tid = create_task(task_type, payload)
        execute_task(tid, handler)
        return tid

    monkeypatch.setattr(module, "submit_task_detached", fake_submit)


def _register(client, username):
    res = client.post("/api/auth/register", json={"username": username, "password": "secret123"})
    assert res.status_code == 200, res.text
    data = res.json()
    return data["user"]["id"], {"Authorization": f"Bearer {data['token']}"}


def _ensure_learning():
    from server.app.core.db import ensure_learning_tables

    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        conn.commit()
    finally:
        conn.close()


class TestLearningResourcesFix:
    def test_java_not_hit_by_javascript(self):
        hits = find_resources("学习 JavaScript 与前端页面开发", [])
        urls = [h["链接"] for h in hits]
        assert not any("oracle.com/javase" in u for u in urls)
        assert any("mozilla.org" in u for u in urls)

    def test_react_frontend_not_hit_by_mcp(self):
        hits = find_resources("学习 React 组件与状态管理", ["React"])
        urls = [h["链接"] for h in hits]
        assert any("react.dev" in u for u in urls)  # 官方中文文档 zh-hans.react.dev
        assert not any("modelcontextprotocol" in u for u in urls)


class TestPlanStaleFix:
    def test_plan_sync_does_not_mark_itself_stale(self):
        _ensure_learning()
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
                " VALUES ('测试', 'form', ?, 80, 60)",
                (json.dumps({"专业技能": ["Java：熟悉"], "项目经历": [], "实习经历": []}, ensure_ascii=False),),
            )
            sid = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_plans"
                " (student_id, job_code, title, weekly_hours, status, based_on_profile_at)"
                " VALUES (?, 'J1', '计划', 10, 'active', ?)",
                (sid, lp.last_profile_updated(sid)),
            )
            pid = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
                " VALUES (?, '短期', '补齐 Redis', '完成', 'done', ?)",
                (pid, json.dumps(["Redis"], ensure_ascii=False)),
            )
            tid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        lp.sync_task_to_profile(tid, plan_id=pid)
        assert lp.get_plan(pid)["stale"] is False
        assert lp.list_plans(sid)[0]["stale"] is False

    def test_archived_plan_pending_is_zero(self):
        _ensure_learning()
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
                " VALUES ('测试', 'form', ?, 80, 60)",
                (json.dumps({"专业技能": ["Java：熟悉"]}, ensure_ascii=False),),
            )
            sid = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours, status)"
                " VALUES (?, 'J1', '旧计划', 10, 'archived')",
                (sid,),
            )
            pid = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
                " VALUES (?, '短期', '补齐 Redis', '完成', 'done', ?)",
                (pid, json.dumps(["Redis"], ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()
        assert lp.list_plans(sid)[0]["待同步技能"] == 0


class TestAttachmentOnboarding:
    def test_blank_account_upload_builds_profile_and_binds_session(self, monkeypatch):
        from server.app.main import app
        from server.app.services import profile_tasks

        monkeypatch.setattr(profile_tasks, "extract_from_resume_text", lambda text: _fake_extract_result())
        _sync_submit(monkeypatch, agent_mod)

        def fake_stream(messages, tools, **kw):
            yield {
                "type": "completed",
                "message": {"content": "已根据简历生成画像，接下来可以发起人岗匹配。", "tool_calls": []},
                "usage": {},
            }

        monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)
        client = TestClient(app)
        uid, headers = _register(client, "blank1")
        res = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("张三\n本科 软件工程\n熟悉 Java、MySQL"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "new"},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        up = res.json()
        assert up["attachment_id"] > 0 and up["session_id"] > 0
        events = list(
            drive_session(
                up["session_id"], attachment_id=up["attachment_id"], user={"uid": uid, "username": "blank1"}
            )
        )
        done = next(e for e in events if e["type"] == "tool_done" and e["tool"] == "create_profile_from_upload")
        assert done["payload"]["status"] == "done"
        new_sid = int(done["payload"]["student_id"])
        assert done["payload"]["操作"] == "新建画像"
        assert any(e["type"] == "final_answer" for e in events)
        conn = get_conn()
        try:
            student = conn.execute("SELECT user_id, name FROM students WHERE id = ?", (new_sid,)).fetchone()
            session = conn.execute("SELECT student_id, user_id FROM agent_sessions WHERE id = ?", (up["session_id"],)).fetchone()
            upload = conn.execute("SELECT COUNT(*) AS c FROM resume_uploads WHERE student_id = ?", (new_sid,)).fetchone()
            att = conn.execute("SELECT status FROM agent_attachments WHERE id = ?", (up["attachment_id"],)).fetchone()
        finally:
            conn.close()
        assert student["user_id"] == uid and student["name"] == "张三"
        assert session["student_id"] == new_sid and session["user_id"] == uid
        assert upload["c"] == 1
        assert att["status"] == "consumed"

    def test_update_current_profile_from_attachment_archives_history(self, monkeypatch):
        from server.app.main import app
        from server.app.services import profile_tasks

        monkeypatch.setattr(profile_tasks, "extract_from_resume_text", lambda text: _fake_extract_result())
        _sync_submit(monkeypatch, agent_mod)

        def fake_stream(messages, tools, **kw):
            yield {
                "type": "completed",
                "message": {"content": "画像已更新。", "tool_calls": []},
                "usage": {},
            }

        monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)
        client = TestClient(app)
        uid, headers = _register(client, "update1")
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
                " VALUES ('旧画像', 'form', ?, 60, 50, ?)",
                (json.dumps({"专业技能": ["Java：了解"], "姓名": "旧画像"}, ensure_ascii=False), uid),
            )
            sid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        res = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("张三\n本科 软件工程\n熟悉 Java、MySQL"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "update", "student_id": str(sid)},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        up = res.json()
        events = list(
            drive_session(up["session_id"], attachment_id=up["attachment_id"], user={"uid": uid, "username": "update1"})
        )
        done = next(e for e in events if e["type"] == "tool_done" and e["tool"] == "create_profile_from_upload")
        assert done["payload"]["操作"] == "更新当前画像"
        assert int(done["payload"]["student_id"]) == sid
        conn = get_conn()
        try:
            student = conn.execute(
                "SELECT name, profile_json, user_id FROM students WHERE id = ?", (sid,)
            ).fetchone()
            hist = conn.execute(
                "SELECT COUNT(*) AS c FROM profile_history WHERE student_id = ? AND source = 'reupload'",
                (sid,),
            ).fetchone()
            count = conn.execute("SELECT COUNT(*) AS c FROM students WHERE user_id = ?", (uid,)).fetchone()
        finally:
            conn.close()
        assert student["name"] == "旧画像" and student["user_id"] == uid
        assert json.loads(student["profile_json"])["姓名"] == "张三"
        assert hist["c"] == 1
        assert count["c"] == 1  # 更新当前画像不新建档案

    def test_blank_session_rename_delete_with_user_binding(self):
        from server.app.main import app

        client = TestClient(app)
        _uid_a, headers_a = _register(client, "renameA")
        _uid_b, headers_b = _register(client, "renameB")
        res = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("王五\n本科 计算机\n熟悉 Python"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "new"},
            headers=headers_a,
        )
        assert res.status_code == 200
        sid = res.json()["session_id"]
        assert client.patch(f"/api/agent/sessions/{sid}", json={"title": "新会话"}, headers=headers_b).status_code == 403
        ok = client.patch(f"/api/agent/sessions/{sid}", json={"title": "我的简历对话"}, headers=headers_a)
        assert ok.status_code == 200 and ok.json()["custom_title"] == "我的简历对话"
        assert client.delete(f"/api/agent/sessions/{sid}", headers=headers_b).status_code == 403
        deleted = client.delete(f"/api/agent/sessions/{sid}", headers=headers_a)
        assert deleted.status_code == 200

    def test_upload_rejects_other_user_session(self):
        from server.app.main import app

        client = TestClient(app)
        _uid_a, headers_a = _register(client, "alice9")
        _uid_b, headers_b = _register(client, "bob9")
        res = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("李四\n本科 计算机\n熟悉 Python"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "new"},
            headers=headers_a,
        )
        assert res.status_code == 200
        sid = res.json()["session_id"]
        res2 = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("李四\n本科 计算机\n熟悉 Python"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "new", "session_id": str(sid)},
            headers=headers_b,
        )
        assert res2.status_code == 403

    def test_tool_ownership_rejects_other_user_student(self):
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
                " VALUES ('Alice学生', 'form', ?, 70, 60, 1)",
                (json.dumps({"专业技能": ["Java：熟悉"]}, ensure_ascii=False),),
            )
            sid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["get_student_summary"]
        args = validate_args(spec, "{}")
        with pytest.raises(ToolError, match="不属于当前账号"):
            spec.handler(args, AgentContext(default_student_id=sid, user={"uid": 2}), lambda e: None)

    def test_no_student_context_rejects_explicit_student_id(self):
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
                " VALUES ('Alice学生', 'form', ?, 70, 60, 1)",
                (json.dumps({"专业技能": ["Java：熟悉"]}, ensure_ascii=False),),
            )
            sid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["get_student_summary"]
        args = validate_args(spec, json.dumps({"student_id": sid}))
        with pytest.raises(ToolError, match="没有可用的学生画像"):
            spec.handler(args, AgentContext(user={"uid": 1}), lambda e: None)

    def test_attachment_claim_is_atomic_and_blocks_second_run(self):
        from server.app.main import app
        from server.app.services.agent_attachments import claim_attachment
        from server.app.services.agent_onboarding import run_attachment_profile_task

        client = TestClient(app)
        _uid, headers = _register(client, "claim1")
        res = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", _make_docx("张三\n本科 软件工程\n熟悉 Java"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"mode": "new"},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        aid = int(res.json()["attachment_id"])
        # 并发/重试场景：只有一个请求能占用成功，另一个任务主体必须被拒绝
        assert claim_attachment(aid) is True
        assert claim_attachment(aid) is False
        with pytest.raises(ValueError, match="已处理或已失效"):
            run_attachment_profile_task(aid, lambda *a, **kw: None)

    def test_invalid_resume_upload_leaves_no_orphan_session(self):
        from server.app.core.db import ensure_agent_tables
        from server.app.main import app

        client = TestClient(app)
        uid, headers = _register(client, "orphan1")
        conn = get_conn()
        try:
            ensure_agent_tables(conn)
            before = conn.execute(
                "SELECT COUNT(*) AS c FROM agent_sessions WHERE user_id = ?", (uid,)
            ).fetchone()["c"]
        finally:
            conn.close()
        bad = client.post(
            "/api/agent/attachments/resume",
            files={"file": ("resume.docx", b"", "application/octet-stream")},
            data={"mode": "new"},
            headers=headers,
        )
        assert bad.status_code == 400
        conn = get_conn()
        try:
            ensure_agent_tables(conn)
            after = conn.execute(
                "SELECT COUNT(*) AS c FROM agent_sessions WHERE user_id = ?", (uid,)
            ).fetchone()["c"]
        finally:
            conn.close()
        assert after == before


class TestNewTools:
    def _seed_student(self, user_id=None):
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
                " VALUES ('测试学生', 'form', ?, 80, 60, ?)",
                (
                    json.dumps(
                        {
                            "姓名": "测试学生",
                            "学历": "本科",
                            "专业": "软件工程",
                            "专业技能": ["Java：熟悉"],
                            "证书清单": [],
                            "项目经历": [],
                            "实习经历": [],
                            "维度强度": {},
                            "维度依据": {},
                            "竞争力评分": 60,
                            "竞争力理由": "",
                            "画像依据": [],
                        },
                        ensure_ascii=False,
                    ),
                    user_id,
                ),
            )
            sid = int(cur.lastrowid)
            conn.commit()
            return sid
        finally:
            conn.close()

    def test_profile_status_and_text_supplement(self, monkeypatch):
        sid = self._seed_student()
        status = TOOLS_BY_NAME["get_profile_status"].handler(
            validate_args(TOOLS_BY_NAME["get_profile_status"], "{}"),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert status["status"] == "done" and status["完整度"] == 80

        monkeypatch.setattr(
            profile_supplement,
            "chat_json",
            lambda *a, **kw: (
                ProfilePatch(
                    专业技能=["Docker：熟悉"],
                    项目经历=["课程项目：完成接口开发"],
                    画像依据=["我熟悉 Docker，做过课程项目"],
                ),
                {},
            ),
        )
        payload = TOOLS_BY_NAME["update_profile_from_text"].handler(
            validate_args(TOOLS_BY_NAME["update_profile_from_text"], json.dumps({"text": "我熟悉 Docker，做过课程项目"})),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert payload["status"] == "done" and payload["新增"]["专业技能"] == ["Docker：熟悉"]
        conn = get_conn()
        try:
            row = conn.execute("SELECT profile_json FROM students WHERE id = ?", (sid,)).fetchone()
            hist = conn.execute(
                "SELECT COUNT(*) AS c FROM profile_history WHERE student_id = ? AND source = 'text_supplement'",
                (sid,),
            ).fetchone()
        finally:
            conn.close()
        profile = json.loads(row["profile_json"])
        assert "Docker：熟悉" in profile["专业技能"]
        assert hist["c"] == 1

    def test_create_plan_tool_and_regenerate_uses_plan_job(self, monkeypatch):
        from types import SimpleNamespace
        from server.app.services import agent_tools

        _ensure_learning()
        sid = self._seed_student()
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
                " VALUES ('Java工程师', '测试公司', 'CC_JAVA', '要求精通 Java')"
            )
            conn.execute(
                "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
                " VALUES ('前端工程师', '测试公司', 'CC_WEB', '要求精通 Vue')"
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES ('CC_JAVA', '{}', 1)"
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES ('CC_WEB', '{}', 1)"
            )
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours, status)"
                " VALUES (?, 'CC_WEB', '前端计划', 8, 'active')",
                (sid,),
            )
            plan_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
                " VALUES (?, '短期', '补齐 Redis', '完成', 'pending', ?)",
                (plan_id, json.dumps(["Redis"], ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()

        def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
            return SimpleNamespace(
                标题=f"{job_name}计划",
                任务=[
                    SimpleNamespace(
                        阶段="短期", 标题="补技能", 事项="补齐 Redis", 预计投入="",
                        预计小时=4, 预计周数=1, 验收标准="", 验收项=["完成练习"], 资源起点="",
                    )
                ],
            )

        monkeypatch.setattr(lp, "_refine", fake_refine)
        _sync_submit(monkeypatch, agent_tools)
        payload = TOOLS_BY_NAME["create_plan"].handler(
            validate_args(
                TOOLS_BY_NAME["create_plan"],
                json.dumps({"job_keyword": "Java", "weekly_hours": 10, "extra_skills": ["Redis"]}),
            ),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert payload["status"] == "started"
        from server.app.services.task_runner import get_task

        task = get_task(payload["task_id"])
        assert task["status"] == "done"
        new_plan = task["result"]
        assert new_plan["job_code"] == "CC_JAVA"

        # 重新生成旧前端计划：必须使用原计划岗位 CC_WEB，而不是最新岗位
        payload2 = TOOLS_BY_NAME["regenerate_plan"].handler(
            validate_args(TOOLS_BY_NAME["regenerate_plan"], json.dumps({"plan_id": plan_id})),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        task2 = get_task(payload2["task_id"])
        assert task2["status"] == "done" and task2["result"]["job_code"] == "CC_WEB"

        # 多候选关键词：返回歧义候选让用户选择，不替用户猜岗位
        amb = TOOLS_BY_NAME["create_plan"].handler(
            validate_args(
                TOOLS_BY_NAME["create_plan"],
                json.dumps({"job_keyword": "工程师", "weekly_hours": 10}),
            ),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert amb["status"] == "ambiguous" and len(amb["候选岗位"]) >= 2

        # 原计划岗位画像缺失时回退到参数里的岗位线索
        conn = get_conn()
        try:
            conn.execute("DELETE FROM job_portraits WHERE job_code = 'CC_WEB'")
            conn.commit()
        finally:
            conn.close()
        payload3 = TOOLS_BY_NAME["regenerate_plan"].handler(
            validate_args(
                TOOLS_BY_NAME["regenerate_plan"],
                json.dumps({"plan_id": plan_id, "job_keyword": "Java"}),
            ),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        task3 = get_task(payload3["task_id"])
        assert task3["status"] == "done" and task3["result"]["job_code"] == "CC_JAVA"

    def test_update_plan_task_rejects_archived_plan(self):
        _ensure_learning()
        sid = self._seed_student()
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours, status)"
                " VALUES (?, 'J1', '旧计划', 10, 'archived')",
                (sid,),
            )
            pid = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
                " VALUES (?, '短期', '补 Redis', '完成', 'pending', '[]')",
                (pid,),
            )
            tid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(ToolError, match="旧计划"):
            TOOLS_BY_NAME["update_plan_task"].handler(
                validate_args(TOOLS_BY_NAME["update_plan_task"], json.dumps({"task_id": tid, "status": "done"})),
                AgentContext(default_student_id=sid),
                lambda e: None,
            )

    def test_search_jobs_and_report_detail(self):
        from server.app.services.report import save_report
        from server.tests.test_report import _sample_report

        sid = self._seed_student()
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
                " VALUES ('Java工程师', '测试公司', 'CC_JAVA', '要求精通 Java')"
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES ('CC_JAVA', '{}', 1)"
            )
            conn.commit()
        finally:
            conn.close()
        jobs = TOOLS_BY_NAME["search_jobs"].handler(
            validate_args(TOOLS_BY_NAME["search_jobs"], json.dumps({"keyword": "Java"})),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert jobs["岗位"] and jobs["岗位"][0]["职位编码"] == "CC_JAVA"
        rid = save_report(sid, "CC_JAVA", _sample_report(), {"complete": True, "缺失项": []})
        detail = TOOLS_BY_NAME["get_report_detail"].handler(
            validate_args(TOOLS_BY_NAME["get_report_detail"], "{}"),
            AgentContext(default_student_id=sid),
            lambda e: None,
        )
        assert detail["status"] == "done" and detail["报告id"] == rid
        assert detail["详情路由"].endswith(f"report_id={rid}")
