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
        assert any("go.dev" in h["链接"] for h in hits)

        agent_hits = find_resources("Agent 小项目：ReAct 与 MCP", ["React"])
        assert agent_hits
        assert all("react.dev" not in h["链接"] for h in agent_hits)

    def test_unknown_text_returns_empty(self):
        assert find_resources("量子纠缠与星际航行", []) == []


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
