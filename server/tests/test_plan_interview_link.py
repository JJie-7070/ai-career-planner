# -*- coding: utf-8 -*-
"""生涯报告 / 模拟面试 / 成长计划三向关联测试（确定性，LLM 用假实现）。"""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from server.app.core.db import ensure_learning_tables, get_conn
from server.app.services import learning_plan as lp
from server.app.services.learning_plan import (
    append_interview_tasks,
    collect_seeds,
    create_plan,
    get_plan,
    list_plans,
    regenerate_plan,
    update_task_status,
)


def _insert_student(skills=("Java：熟练掌握",)) -> int:
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
            "VALUES ('联动学生', 'test', ?, 0.8, 60)",
            (json.dumps({
                "姓名": "联动学生", "学历": "本科", "专业": "软件工程",
                "专业技能": list(skills), "项目经历": [], "实习经历": [], "证书清单": [],
            }, ensure_ascii=False),),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _insert_report(student_id: int, job_code: str, items: list[str], created_at: str = "") -> int:
    content = {
        "行动计划": [
            {"阶段": "短期", "行动项": [{"事项": item, "依据": "测试"} for item in items]}
        ],
        "标题": "测试报告",
    }
    conn = get_conn()
    try:
        if created_at:
            cur = conn.execute(
                "INSERT INTO reports (student_id, job_code, title, content_json, created_at)"
                " VALUES (?, ?, 't', ?, ?)",
                (student_id, job_code, json.dumps(content, ensure_ascii=False), created_at),
            )
        else:
            cur = conn.execute(
                "INSERT INTO reports (student_id, job_code, title, content_json)"
                " VALUES (?, ?, 't', ?)",
                (student_id, job_code, json.dumps(content, ensure_ascii=False)),
            )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _insert_interview(
    student_id: int,
    job_code: str,
    weak_skills: list[str],
    *,
    status: str = "finished",
    ended_at: str = "2099-01-01 00:00:00",
    unmapped: list[str] | None = None,
) -> int:
    from server.app.services.interview import ensure_interview_tables

    overall = json.dumps({
        "overall_score": 68,
        "weak_skills": weak_skills,
        "weak_skills_unmapped": unmapped or [],
    }, ensure_ascii=False) if status == "finished" else ""
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        cur = conn.execute(
            "INSERT INTO interview_sessions"
            " (student_id, job_code, status, overall_json, ended_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (student_id, job_code, status, overall, ended_at if status == "finished" else ""),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _patch_refine(monkeypatch, captured=None):
    class MT(BaseModel):
        阶段: str = "短期"
        事项: str
        标题: str = ""
        预计投入: str = ""
        预计小时: float = 0
        预计周数: float = 0
        验收标准: str = ""
        验收项: list[str] = Field(default_factory=list)
        资源起点: str = ""

    class PD(BaseModel):
        标题: str = "联动测试计划"
        任务: list[MT] = Field(default_factory=list)

    def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
        if captured is not None:
            captured.append({"seeds": seeds, "weekly_hours": weekly_hours, "job": job_name})
        return PD(标题="联动测试计划", 任务=[
            MT(阶段=s["阶段"], 事项=s["事项"], 标题=s["事项"][:18],
               验收项=[f"完成：{s['事项'][:12]}"], 资源起点="官方文档")
            for s in seeds
        ])

    monkeypatch.setattr(lp, "_refine", fake_refine)


def test_report_seed_filtered_by_job_code():
    student = _insert_student()
    report_cc1 = _insert_report(student, "CC1", ["CC1 的 SQL 任务"])
    report_cc2 = _insert_report(student, "CC2", ["CC2 的 Docker 任务"])
    assert report_cc1 != report_cc2

    bundle = collect_seeds(student, "CC2", None)
    assert [s["事项"] for s in bundle["seeds"]] == ["CC2 的 Docker 任务"]
    assert bundle["seeds"][0]["source_type"] == "report"
    assert bundle["seeds"][0]["source_ref_id"] == report_cc2
    assert bundle["sources"][0]["type"] == "report"
    assert bundle["sources"][0]["id"] == report_cc2


def test_collect_seeds_merges_report_and_interview_sources():
    student = _insert_student()
    report_id = _insert_report(student, "CC1", ["报告任务 A"])
    session_id = _insert_interview(student, "CC1", ["Redis"], unmapped=["Prompt Engineering"])

    bundle = collect_seeds(student, "CC1", None)
    subjects = [s["事项"] for s in bundle["seeds"]]
    assert any("报告任务 A" in s for s in subjects)
    assert any("面试演练薄弱项：Redis" in s for s in subjects)
    assert bundle["source"] == "report"
    assert "report" in bundle["source_tags"] and "interview" in bundle["source_tags"]
    source_types = {(s["type"], s["id"]) for s in bundle["sources"]}
    assert ("report", report_id) in source_types
    assert ("interview", session_id) in source_types
    interview_seed = next(s for s in bundle["seeds"] if s["source_type"] == "interview")
    assert interview_seed["source_ref_id"] == session_id
    assert interview_seed["source_skill"] == "Redis"


def test_create_plan_persists_sources_and_combined_title(monkeypatch):
    student = _insert_student()
    report_id = _insert_report(student, "CC1", ["报告任务 A"])
    session_id = _insert_interview(student, "CC1", ["Redis"])
    _patch_refine(monkeypatch)

    plan = create_plan(student, "CC1", 10)
    assert "来自报告行动计划" in plan["title"]
    assert "面试薄弱项" in plan["title"]
    assert {(s["type"], s["id"]) for s in plan["seed_sources"]} == {
        ("report", report_id), ("interview", session_id)
    }
    report_task = next(t for t in plan["任务"] if t["source_type"] == "report")
    interview_task = next(t for t in plan["任务"] if t["source_type"] == "interview")
    assert report_task["source_ref_id"] == report_id
    assert interview_task["source_ref_id"] == session_id
    assert interview_task["source_skill"] == "Redis"


def test_create_plan_uses_explicit_interview_session(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    old_session = _insert_interview(student, "CC1", ["Redis"])
    new_session = _insert_interview(student, "CC1", ["Docker"])
    _patch_refine(monkeypatch)

    plan = create_plan(student, "CC1", 10, interview_session_id=old_session)
    interview_tasks = [t for t in plan["任务"] if t["source_type"] == "interview"]
    assert len(interview_tasks) == 1
    assert interview_tasks[0]["source_skill"] == "Redis"
    assert interview_tasks[0]["source_ref_id"] == old_session
    assert new_session != old_session


def test_append_interview_tasks_keeps_progress_and_dedupes(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    task_id = plan["任务"][0]["id"]
    update_task_status(plan["id"], task_id, "done")
    session_id = _insert_interview(student, "CC1", ["Redis"])

    result = append_interview_tasks(plan["id"], session_id)
    assert result["tasks_added"] == 1
    assert result["added_skills"] == ["Redis"]
    assert result["skipped_skills"] == []
    updated = get_plan(plan["id"])
    assert updated["status"] == "active"
    assert updated["进度"]["完成"] == 1
    added = next(t for t in updated["任务"] if t["source_type"] == "interview")
    assert added["source_skill"] == "Redis"
    assert added["source_ref_id"] == session_id
    assert any(s["type"] == "interview" and s["id"] == session_id for s in updated["seed_sources"])

    again = append_interview_tasks(plan["id"], session_id)
    assert again["tasks_added"] == 0
    assert again["added_skills"] == []
    assert again["skipped_skills"] == ["Redis"]
    assert len(get_plan(plan["id"])["任务"]) == len(updated["任务"])


def test_append_skips_legacy_interview_task_but_not_mysql_for_sql(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO learning_tasks (plan_id, 阶段, 事项, title, sort)"
            " VALUES (?, '短期', '完成 MySQL 面试强化练习', 'MySQL 面试薄弱项强化', 9)",
            (plan["id"],),
        )
        conn.commit()
    finally:
        conn.close()
    session_id = _insert_interview(student, "CC1", ["MySQL", "SQL"])
    result = append_interview_tasks(plan["id"], session_id)
    assert result["skipped_skills"] == ["MySQL"]
    assert result["added_skills"] == ["SQL"]


def test_append_interview_tasks_validates_plan_and_session(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)

    wrong_job_session = _insert_interview(student, "CC2", ["Redis"])
    with pytest.raises(ValueError, match="岗位"):
        append_interview_tasks(plan["id"], wrong_job_session)

    unfinished = _insert_interview(student, "CC1", [], status="in_progress")
    with pytest.raises(ValueError, match="尚未完成评估"):
        append_interview_tasks(plan["id"], unfinished)

    conn = get_conn()
    try:
        conn.execute("UPDATE learning_plans SET status = 'archived' WHERE id = ?", (plan["id"],))
        conn.commit()
    finally:
        conn.close()
    finished = _insert_interview(student, "CC1", ["Redis"])
    with pytest.raises(ValueError, match="旧计划"):
        append_interview_tasks(plan["id"], finished)


def test_source_updates_detect_newer_report_and_interview(monkeypatch):
    student = _insert_student()
    old_report = _insert_report(student, "CC1", ["旧报告任务"], created_at="2026-01-01 00:00:00")
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    assert get_plan(plan["id"])["source_updates"] == {
        "newer_report": None, "newer_interview": None,
    }

    new_report = _insert_report(student, "CC1", ["新报告任务"], created_at="2099-01-01 00:00:00")
    session_id = _insert_interview(student, "CC1", ["Redis"], ended_at="2099-01-02 00:00:00")
    updates = get_plan(plan["id"])["source_updates"]
    assert updates["newer_report"]["id"] == new_report
    assert updates["newer_interview"]["id"] == session_id
    assert updates["newer_interview"]["weak_skills"] == ["Redis"]
    assert updates["newer_report"]["id"] != old_report

    listed = next(p for p in list_plans(student) if p["id"] == plan["id"])
    assert listed["source_updates"]["newer_interview"]["id"] == session_id


def test_api_append_from_interview(monkeypatch):
    from server.app.main import app

    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    session_id = _insert_interview(student, "CC1", ["Redis"])

    client = TestClient(app)
    resp = client.post(
        f"/api/plans/{plan['id']}/tasks/from-interview",
        json={"interview_session_id": session_id},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["added_skills"] == ["Redis"]
    assert data["tasks_added"] == 1
    assert data["plan"]["id"] == plan["id"]

    wrong = client.post(
        f"/api/plans/{plan['id']}/tasks/from-interview",
        json={"interview_session_id": 999999},
    )
    assert wrong.status_code == 400


def test_migration_v11_columns_present():
    from server.app.core.migrations import MIGRATIONS

    assert any(version == 11 and name == "plan_task_sources" for version, name, _ in MIGRATIONS)
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        plan_cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_plans)")}
        task_cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_tasks)")}
    finally:
        conn.close()
    assert "seed_sources" in plan_cols
    assert {"source_type", "source_ref_id", "source_skill"} <= task_cols


def test_regenerate_plan_uses_plan_job_and_archives_old(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    old = create_plan(student, "CC1", 10)
    new = regenerate_plan(old["id"], weekly_hours=8)
    assert new["id"] != old["id"]
    assert new["student_id"] == student
    assert new["job_code"] == "CC1"
    assert new["weekly_hours"] == 8
    assert new["status"] == "active"
    assert get_plan(old["id"])["status"] == "archived"


def test_regenerate_plan_rejects_archived_and_mismatched_session(monkeypatch):
    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    old = create_plan(student, "CC1", 10)
    session_cc2 = _insert_interview(student, "CC2", ["Redis"])
    with pytest.raises(ValueError, match="岗位"):
        regenerate_plan(old["id"], interview_session_id=session_cc2)
    new = regenerate_plan(old["id"], weekly_hours=8)
    with pytest.raises(ValueError, match="旧计划"):
        regenerate_plan(old["id"])
    assert get_plan(new["id"])["status"] == "active"


def test_api_regenerate_plan(monkeypatch):
    from server.app.main import app

    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    session_cc2 = _insert_interview(student, "CC2", ["Redis"])
    client = TestClient(app)
    bad = client.post(
        f"/api/plans/{plan['id']}/regenerate",
        json={"weekly_hours": 8, "interview_session_id": session_cc2},
    )
    assert bad.status_code == 400
    ok = client.post(f"/api/plans/{plan['id']}/regenerate", json={"weekly_hours": 8})
    assert ok.status_code == 200
    data = ok.json()
    assert data["job_code"] == "CC1" and data["weekly_hours"] == 8
    assert get_plan(plan["id"])["status"] == "archived"


def test_seed_id_alignment_keeps_source_and_fallback(monkeypatch):
    class MT(BaseModel):
        阶段: str = "短期"
        seed_id: str = ""
        事项: str
        标题: str = ""

    class PD(BaseModel):
        标题: str = "对齐测试计划"
        任务: list[MT] = Field(default_factory=list)

    student = _insert_student()
    report_id = _insert_report(student, "CC1", ["报告任务 A"])
    session_id = _insert_interview(student, "CC1", ["Redis"])

    def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
        # 只返回报告种子（S2）的任务，Redis 种子（S1）缺失，应由兜底任务补齐
        return PD(标题="对齐测试计划", 任务=[MT(seed_id="S2", 事项="报告任务 A 细化")])

    monkeypatch.setattr(lp, "_refine", fake_refine)
    plan = create_plan(student, "CC1", 10)
    report_task = next(t for t in plan["任务"] if t["source_type"] == "report")
    interview_task = next(t for t in plan["任务"] if t["source_type"] == "interview")
    assert report_task["source_ref_id"] == report_id
    assert interview_task["source_ref_id"] == session_id
    assert interview_task["source_skill"] == "Redis"
    assert "Redis" in interview_task["事项"]


def test_append_interview_tasks_falls_back_when_llm_returns_fewer(monkeypatch):
    class MT(BaseModel):
        阶段: str = "短期"
        seed_id: str = ""
        事项: str
        标题: str = ""

    class PD(BaseModel):
        标题: str = "追加测试"
        任务: list[MT] = Field(default_factory=list)

    student = _insert_student()
    _insert_report(student, "CC1", ["报告任务 A"])
    _patch_refine(monkeypatch)
    plan = create_plan(student, "CC1", 10)
    session_id = _insert_interview(student, "CC1", ["Redis", "Kafka"])

    def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
        # 只返回第二个种子的任务，第一个种子应走确定性兜底
        target = seeds[1]
        return PD(标题="追加测试", 任务=[MT(seed_id=target["seed_id"], 事项=target["事项"])])

    monkeypatch.setattr(lp, "_refine", fake_refine)
    res = append_interview_tasks(plan["id"], session_id)
    assert res["tasks_added"] == 2
    assert set(res["added_skills"]) == {"Redis", "Kafka"}
    updated = get_plan(plan["id"])
    added = [t for t in updated["任务"] if t["source_type"] == "interview"]
    assert {t["source_skill"] for t in added} == {"Redis", "Kafka"}
