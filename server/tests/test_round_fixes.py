# -*- coding: utf-8 -*-
"""本轮体验问题修复的回归测试：资源并入计划、单当前计划、备注、归属与简历确认改写。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.core.db import get_conn
from server.app.models.resume import ResumeContent
from server.app.services import learning_plan as lp
from server.app.services.learning_resources import find_resources
from server.app.services.resume_skill import _apply_confirmed_changes
from server.app.services.resume_store import save_resume_document, update_suggestion_state


def _seed_student(user_id: int | None = None) -> int:
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
            " VALUES ('测试学生', 'resume', ?, 80, 70, ?)",
            (json.dumps({"专业技能": ["Python：熟悉"], "项目经历": ["项目A"], "实习经历": []}, ensure_ascii=False), user_id),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _seed_report(student_id: int) -> None:
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO reports (student_id, job_code, title, content_json, completeness_json)"
            " VALUES (?, 'CC1', '测试报告', ?, '{}')",
            (
                student_id,
                json.dumps(
                    {"行动计划": [{"阶段": "短期", "行动项": [{"事项": "补齐 Redis 缓存", "依据": ""}]}]},
                    ensure_ascii=False,
                ),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
    return SimpleNamespace(
        标题="Java 方向成长计划",
        任务=[
            SimpleNamespace(
                阶段="短期",
                标题="补齐 Redis 缓存",
                事项="学习 Redis 缓存与淘汰策略，完成一个小练习。",
                预计投入="",
                预计小时=6,
                预计周数=1,
                验收标准="",
                验收项=["完成缓存练习", "写出淘汰策略说明"],
                资源起点="Redis 官方文档",
            )
        ],
    )


class TestLearningResources:
    def test_real_links_and_no_react_confusion(self):
        hits = find_resources("用 Go 完成一个后端服务并学习 Docker 部署", ["Go", "Docker"])
        assert hits and all(h["链接"].startswith("https://") for h in hits)
        assert any("golang.google.cn" in h["链接"] for h in hits)

        agent_hits = find_resources("Agent 小项目：ReAct 与 MCP", ["React"])
        assert agent_hits
        assert all("react.dev" not in h["链接"] for h in agent_hits)

    def test_unknown_text_returns_empty(self):
        assert find_resources("量子纠缠与星际航行", []) == []

    def test_registry_links_and_curated_sources(self):
        from server.app.services.learning_resources import RESOURCE_REGISTRY

        links = [item["链接"] for item in RESOURCE_REGISTRY]
        assert len(links) == len(set(links)), "资源链接不应重复"
        assert all(link.startswith("https://") for link in links)
        assert not any("huggingface.co" in link for link in links), "HF 链接应使用境内可访问镜像"
        types = {item["类型"] for item in RESOURCE_REGISTRY}
        assert {"视频课程", "开源项目"} <= types
        bili = [i for i in RESOURCE_REGISTRY if i["类型"] == "视频课程"]
        gh = [i for i in RESOURCE_REGISTRY if i["类型"] == "开源项目"]
        assert bili and all("bilibili.com/video/BV" in i["链接"] for i in bili)
        assert gh and all("github.com/" in i["链接"] for i in gh)

    def test_find_resources_mixes_primary_and_curated(self):
        hits = find_resources("学习 Python 基础语法与面向对象", ["Python"])
        assert len(hits) == 2
        assert any("docs.python.org" in h["链接"] for h in hits)
        assert any(h["类型"] in ("视频课程", "开源项目") for h in hits)

        # 项目实战类任务优先开源项目
        proj = find_resources("用 FastAPI 完成一个全栈项目并部署上线", ["FastAPI"])
        assert any("fastapi.tiangolo.com" in h["链接"] for h in proj)
        assert any(h["类型"] == "开源项目" and "github.com" in h["链接"] for h in proj)


class TestPlanLifecycle:
    def test_same_job_keeps_single_active_plan_and_archives_old(self, monkeypatch):
        sid = _seed_student()
        _seed_report(sid)
        monkeypatch.setattr(lp, "_refine", _fake_refine)
        first = lp.create_plan(sid, "CC1", 10)
        second = lp.create_plan(sid, "CC1", 8)
        plans = lp.list_plans(sid)
        active = [p for p in plans if p["status"] == "active"]
        archived = [p for p in plans if p["status"] == "archived"]
        assert len(active) == 1 and active[0]["id"] == second["id"]
        assert len(archived) == 1 and archived[0]["id"] == first["id"]
        assert lp.get_plan(first["id"])["status"] == "archived"
        assert second["任务"][0]["学习资源"], "任务应带真实学习资源"

    def test_reactivate_old_plan_swaps_current_without_touching_profile(self, monkeypatch):
        sid = _seed_student()
        _seed_report(sid)
        monkeypatch.setattr(lp, "_refine", _fake_refine)
        first = lp.create_plan(sid, "CC1", 10)
        second = lp.create_plan(sid, "CC1", 8)
        conn = get_conn()
        try:
            before_profile = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (sid,)
            ).fetchone()["profile_json"]
        finally:
            conn.close()
        restored = lp.reactivate_plan(first["id"])
        assert restored["status"] == "active"
        assert lp.get_plan(second["id"])["status"] == "archived"
        active = [p for p in lp.list_plans(sid) if p["status"] == "active"]
        assert len(active) == 1 and active[0]["id"] == first["id"]
        conn = get_conn()
        try:
            after_profile = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (sid,)
            ).fetchone()["profile_json"]
        finally:
            conn.close()
        assert after_profile == before_profile

    def test_edit_plan_and_task_fields(self, monkeypatch):
        sid = _seed_student()
        _seed_report(sid)
        monkeypatch.setattr(lp, "_refine", _fake_refine)
        plan = lp.create_plan(sid, "CC1", 10)
        task_id = plan["任务"][0]["id"]
        updated = lp.update_plan_fields(plan["id"], {"title": "新计划名", "weekly_hours": 12})
        assert updated["title"] == "新计划名" and updated["weekly_hours"] == 12
        edited = lp.update_task_fields(plan["id"], task_id, {
            "title": "新标题",
            "事项": "学习 Docker 部署",
            "estimated_hours": 8,
            "验收项": ["完成镜像构建", "写出部署说明"],
        })
        task = edited["任务"][0]
        assert task["标题"] == "新标题"
        assert task["预计小时"] == 8
        assert task["验收项"] == ["完成镜像构建", "写出部署说明"]
        assert "Docker" in task["skill_tags"]


class TestRemarkAndOwnership:
    def test_remark_list_and_update(self):
        from server.app.api.students import StudentRemarkRequest, list_students, update_student_remark

        sid = _seed_student(user_id=1)
        res = update_student_remark(sid, StudentRemarkRequest(remark="2026 春招版"), {"uid": 1})
        assert res["remark"] == "2026 春招版"
        items = list_students(None, {"uid": 1})["items"]
        assert items[0]["remark"] == "2026 春招版"

    def test_legacy_profile_not_visible_to_logged_in_user(self):
        from fastapi import HTTPException

        from server.app.core.ownership import accessible_student_ids, assert_owner

        legacy = _seed_student(user_id=None)
        own = _seed_student(user_id=7)
        assert legacy not in accessible_student_ids({"uid": 7})
        assert own in accessible_student_ids({"uid": 7})
        with pytest.raises(HTTPException):
            assert_owner(None, {"uid": 7})
        assert_owner(None, None)


class TestResumeConfirmedChanges:
    def test_objective_and_supplement_applied_with_audit_flag(self):
        content = ResumeContent(objective="旧意向", skills=["Python：熟悉"])
        changes: list[dict] = []
        _apply_confirmed_changes(
            content,
            changes,
            "Agent 开发工程师（全栈）",
            [{"section": "专业技能", "text": "Hive：熟悉"}],
        )
        assert content.objective == "Agent 开发工程师（全栈）"
        assert "Hive：熟悉" in content.skills
        assert len(changes) == 2
        assert all(c.get("user_confirmed") for c in changes)
        assert changes[0]["original"] == "旧意向"

    def test_suggestion_state_persisted(self):
        conn = get_conn()
        try:
            from server.app.services.resume_store import ensure_resume_tables

            ensure_resume_tables(conn)
            conn.commit()
        finally:
            conn.close()
        from server.app.services import resume_store

        doc_id = save_resume_document(
            1, "CC1", "tech", 1,
            resume_store.ROOT / "resumes" / "1" / "test.docx",
            {"changes": [], "rejected": [], "suggestions": [{"section": "求职意向", "text": "新意向"}]},
        )
        updated = update_suggestion_state(doc_id, 0, "ignored")
        assert updated["diff"]["suggestion_states"]["0"]["status"] == "ignored"


class TestJobPathsEndpoint:
    """职业图谱页移除后：岗位发展路径由轻量接口承接（晋升在前、过滤非 CS 噪声）。"""

    def _seed_edges(self):
        conn = get_conn()
        try:
            conn.execute("DELETE FROM graph_edges")
            conn.executemany(
                "INSERT INTO graph_edges (edge_type, from_job, to_job, note) VALUES (?, ?, ?, ?)",
                [
                    ("换岗", "Java", "前端开发", "转全栈开发：补齐前端框架与页面工程化"),
                    ("晋升", "Java", "项目经理/主管", "后端技术骨干转项目管理通道"),
                    ("换岗", "Java", "销售助理", "噪声岗位应被过滤"),
                    ("换岗", "销售助理", "Java", "非 CS 起点岗位不返回路径"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

    def test_paths_promotion_first_and_filters_noise(self):
        from fastapi.testclient import TestClient
        from server.app.main import app

        self._seed_edges()
        client = TestClient(app)
        res = client.get("/api/jobs/paths", params={"job_name": "Java"})
        assert res.status_code == 200
        data = res.json()
        assert data["job_name"] == "Java"
        targets = [p["目标岗位"] for p in data["paths"]]
        assert targets[0] == "项目经理/主管" and data["paths"][0]["边类型"] == "晋升"
        assert "前端开发" in targets
        assert "销售助理" not in targets

    def test_paths_empty_for_unknown_or_noise_job(self):
        from fastapi.testclient import TestClient
        from server.app.main import app

        self._seed_edges()
        client = TestClient(app)
        assert client.get("/api/jobs/paths", params={"job_name": "不存在的岗位"}).json()["paths"] == []
        assert client.get("/api/jobs/paths", params={"job_name": "销售助理"}).json()["paths"] == []
        assert client.get("/api/jobs/paths").json()["paths"] == []

    def test_old_graph_endpoint_removed(self):
        from fastapi.testclient import TestClient
        from server.app.main import app

        client = TestClient(app)
        assert client.get("/api/jobs/graph").status_code == 404


class TestStudentProgressEndpoint:
    """顶部核心链路步骤条的数据事实接口。"""

    def _seed_student(self, user_id=None):
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id)"
                " VALUES ('链路测试', 'form', ?, 60, 40, ?)",
                (json.dumps({"专业技能": ["Python：熟悉"]}, ensure_ascii=False), user_id),
            )
            sid = int(cur.lastrowid)
            conn.commit()
            return sid
        finally:
            conn.close()

    def test_progress_reflects_profile_match_report_facts(self):
        from fastapi.testclient import TestClient
        from server.app.core.db import ensure_match_results_table
        from server.app.main import app

        sid = self._seed_student()
        client = TestClient(app)
        data = client.get(f"/api/students/{sid}/progress").json()
        assert data == {"student_id": sid, "has_profile": True, "has_match": False, "has_report": False}

        conn = get_conn()
        try:
            ensure_match_results_table(conn)
            conn.execute(
                "INSERT INTO match_results (student_id, job_code, source, weights_json, result_json, total, grade)"
                " VALUES (?, 'J1', 'single', '{}', '{}', 50, '较低')",
                (sid,),
            )
            conn.execute(
                "INSERT INTO reports (student_id, job_code, title, content_json, completeness_json)"
                " VALUES (?, 'J1', '报告', '{}', '{}')",
                (sid,),
            )
            conn.commit()
        finally:
            conn.close()
        data2 = client.get(f"/api/students/{sid}/progress").json()
        assert data2["has_match"] is True and data2["has_report"] is True

    def test_progress_enforces_ownership(self):
        from fastapi.testclient import TestClient
        from server.app.main import app

        sid = self._seed_student(user_id=1)
        client = TestClient(app)
        assert client.get(f"/api/students/{sid}/progress").status_code == 403
