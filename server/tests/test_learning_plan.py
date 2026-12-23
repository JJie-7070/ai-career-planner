# -*- coding: utf-8 -*-
"""学习计划与成长对比测试（扩展迭代三期 3.3，纯确定性：LLM 细化不测）。

覆盖：播种源收集（报告/匹配短板/演练薄弱）/ 计划 CRUD 与状态流转 /
re-upload 存档 / growth 序列过滤与分隔事件 / 六表级联删除。
"""

import json

import pytest

from server.app.core.db import get_conn
from server.app.services.learning_plan import (
    add_task,
    archive_profile,
    collect_seeds,
    delete_plan,
    delete_task,
    get_plan,
    growth_series,
    last_profile_updated,
    list_plans,
    update_task_status,
)


def _insert_student(skills=("Java：熟练掌握",)) -> int:
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
            "VALUES ('计划学生', 'test', ?, 0.8, 60)",
            (json.dumps({
                "姓名": "计划学生", "学历": "本科", "专业": "软件工程",
                "专业技能": list(skills), "项目经历": [], "实习经历": [], "证书清单": [],
            }, ensure_ascii=False),),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _insert_report(student_id: int, stages: list[dict]) -> int:
    content = {"行动计划": stages, "标题": "测试报告"}
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO reports (student_id, job_code, title, content_json) VALUES (?, 'CC1', 't', ?)",
            (student_id, json.dumps(content, ensure_ascii=False)),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _insert_match(student_id: int, job_code: str = "CC1", total: float = 70.0) -> int:
    conn = get_conn()
    try:
        from server.app.services.match_store import save_match_result

        rid = save_match_result(conn, student_id, job_code, "single", {
            "总分": total, "匹配等级": "较匹配",
            "weights_used": {}, "dimensions": [
                {"维度": "职业技能", "得分": 40.0, "证据": []},
            ],
            "技能匹配": {"required_skills": ["Java"], "matched_skills": ["Java"],
                       "missing_skills": ["Redis"], "长尾归一记录": []},
        })
    finally:
        conn.close()
    return rid


def _patch_refine(monkeypatch, captured):
    """把 _refine 替换为确定性实现，捕获种子输入。"""
    from pydantic import BaseModel, Field

    from server.app.services import learning_plan as lp

    class MT(BaseModel):
        阶段: str = "短期"
        事项: str
        预计投入: str = ""
        验收标准: str = ""
        资源起点: str = ""

    class PD(BaseModel):
        标题: str = "测试计划"
        任务: list[MT] = Field(default_factory=list)

    def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
        captured.append({"seeds": seeds, "weekly_hours": weekly_hours, "job": job_name})
        return PD(标题=f"计划（每周 {weekly_hours}h）", 任务=[
            MT(阶段=s["阶段"], 事项=s["事项"], 预计投入=f"{weekly_hours * 2}h",
               验收标准=f"完成：{s['事项'][:10]}的可验证产出", 资源起点="KB 文档")
            for s in seeds
        ])

    monkeypatch.setattr(lp, "_refine", fake_refine)


@pytest.fixture()
def student():
    return _insert_student()


class TestSeeds:
    def test_report_first(self, student):
        _insert_report(student, [
            {"阶段": "短期", "行动项": [{"事项": "刷 SQL 题 100 道", "依据": "匹配短板"}]},
            {"阶段": "中期", "行动项": [{"事项": "参与实习", "依据": "画像"}]},
        ])
        bundle = collect_seeds(student, "CC1", None)
        assert bundle["source"] == "report"
        assert [s["事项"] for s in bundle["seeds"]] == ["刷 SQL 题 100 道", "参与实习"]

    def test_match_gap_when_no_report(self, student):
        _insert_match(student)
        bundle = collect_seeds(student, "CC1", None)
        assert bundle["source"] == "match"
        assert any("Redis" in s["事项"] for s in bundle["seeds"])
        assert any("职业技能" in s["事项"] for s in bundle["seeds"])

    def test_weak_skills_merged(self, student):
        bundle = collect_seeds(student, None, ["Redis"])
        assert bundle["source"] in ("weak", "match", "report")
        assert any("Redis" in s["事项"] for s in bundle["seeds"])
        assert any("面试演练薄弱项" in s["事项"] for s in bundle["seeds"])

    def test_empty_all(self, student):
        bundle = collect_seeds(student, None, None)
        assert bundle["seeds"] == []

    def test_dedupe(self, student):
        _insert_report(student, [{"阶段": "短期", "行动项": [
            {"事项": "重复事项", "依据": ""}, {"事项": "重复事项", "依据": ""},
        ]}])
        bundle = collect_seeds(student, "CC1", None)
        assert len(bundle["seeds"]) == 1


class TestPlanCrud:
    def test_create_and_progress(self, student, monkeypatch):
        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "补齐 Redis", "依据": ""}]}])
        captured: list = []
        _patch_refine(monkeypatch, captured)
        plan = None
        from server.app.services import learning_plan as lp

        plan = lp.create_plan(student, "CC1", 10)
        assert plan["进度"]["总数"] == 1
        assert "每周 10h" in plan["title"]
        assert "来自报告行动计划" in plan["title"]
        assert captured[0]["weekly_hours"] == 10

    def test_task_status_flow(self, student, monkeypatch):
        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "任务A", "依据": ""}]}])
        _patch_refine(monkeypatch, [])
        from server.app.services import learning_plan as lp

        plan = lp.create_plan(student, "CC1", 8)
        task_id = plan["任务"][0]["id"]
        updated = update_task_status(plan["id"], task_id, "done")
        assert updated["进度"]["完成"] == 1
        with pytest.raises(ValueError):
            update_task_status(plan["id"], task_id, "bad")

    def test_add_and_delete_task(self, student, monkeypatch):
        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "任务A", "依据": ""}]}])
        _patch_refine(monkeypatch, [])
        from server.app.services import learning_plan as lp

        plan = lp.create_plan(student, "CC1", 8)
        plan = add_task(plan["id"], {"事项": "手动添加的任务"})
        assert plan["进度"]["总数"] == 2
        new_task = plan["任务"][-1]
        plan = delete_task(plan["id"], new_task["id"])
        assert plan["进度"]["总数"] == 1

    def test_list_and_delete_plan(self, student, monkeypatch):
        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "任务A", "依据": ""}]}])
        _patch_refine(monkeypatch, [])
        from server.app.services import learning_plan as lp

        plan = lp.create_plan(student, "CC1", 8)
        assert len(list_plans(student)) == 1
        assert delete_plan(plan["id"]) == 1
        assert list_plans(student) == []
        assert get_plan(plan["id"]) is None

    def test_delete_plan_keeps_synced_audit_note(self, student):
        """计划删除后，已同步技能保留，并在画像依据中补记来源审计信息。"""
        from server.app.core.db import ensure_learning_tables

        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours) "
                "VALUES (?, 'CC1', '审计测试计划', 8)",
                (student,),
            )
            plan_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 事项, title, status, skill_tags, synced_at) "
                "VALUES (?, '完成 Redis 缓存练习', 'Redis 缓存', 'done', ?, datetime('now','localtime'))",
                (plan_id, json.dumps(["Redis"], ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()
        assert delete_plan(plan_id) == 1
        conn = get_conn()
        try:
            profile = json.loads(conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student,)
            ).fetchone()["profile_json"])
        finally:
            conn.close()
        assert any("审计测试计划" in x and "已删除" in x and "Redis" in x for x in profile["画像依据"])


class TestProfileHistory:
    def test_archive_and_growth(self, student, monkeypatch):
        _insert_match(student, total=70.0)
        _insert_match(student, job_code="CC2", total=75.0)
        archive_profile(student, json.dumps({"旧": "画像"}), 0.7, 55)
        data = growth_series(student)
        assert [i["total"] for i in data["items"]] == [70.0, 75.0]
        assert len(data["profile_events"]) == 1
        assert last_profile_updated(student)

    def test_growth_filtered_by_job(self, student):
        _insert_match(student, total=70.0)
        _insert_match(student, job_code="CC2", total=75.0)
        data = growth_series(student, job_code="CC2")
        assert [i["total"] for i in data["items"]] == [75.0]

    def test_matrix_excluded(self, student):
        conn = get_conn()
        try:
            from server.app.services.match_store import save_match_result

            save_match_result(conn, student, "CC1", "matrix", {"总分": 99.0, "匹配等级": "x"}, batch_id="m1")
        finally:
            conn.close()
        assert growth_series(student)["items"] == []

    def test_last_updated_falls_back_to_created_at(self, student):
        assert last_profile_updated(student)


class TestCascadeDelete:
    def test_six_table_cascade(self, student, monkeypatch):
        """删除学生：reports + match_results + profile_history + plans + tasks 全清。"""
        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "任务A", "依据": ""}]}])
        _insert_match(student)
        archive_profile(student, "{}", 0.5, 50)
        _patch_refine(monkeypatch, [])
        from fastapi import HTTPException

        from server.app.api.students import delete_student
        from server.app.core.db import DB_FILE, get_conn
        from server.app.services.learning_plan import create_plan

        plan = create_plan(student, "CC1", 8)
        delete_student(student, None)

        conn = get_conn()
        try:
            counts = {
                t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {'id' if t == 'students' else 'student_id'} = ?", (student,)).fetchone()[0]
                for t in ("students", "reports", "match_results", "profile_history", "learning_plans")
            }
            task_left = conn.execute(
                "SELECT COUNT(*) FROM learning_tasks WHERE plan_id = ?", (plan["id"],)
            ).fetchone()[0]
        finally:
            conn.close()
        assert all(v == 0 for v in counts.values())
        assert task_left == 0
        with pytest.raises(HTTPException):
            delete_student(student, None)


class TestStructuredTasks:
    def test_seed_priority_puts_mainline_first_and_caps_optional(self, student):
        _insert_report(student, [{"阶段": "短期", "行动项": [
            {"事项": "学习基础日语，确认岗位是否要求 N3", "依据": ""},
            {"事项": "补齐 MySQL 与 Docker 项目实践", "依据": ""},
            {"事项": "定向探索换岗路径", "依据": ""},
        ]}])
        bundle = collect_seeds(student, "CC1", None)
        subjects = [s["事项"] for s in bundle["seeds"]]
        assert subjects[0].startswith("补齐 MySQL")
        # 有主线任务时探索/门槛类最多保留 1 条
        assert len(subjects) == 2

    def test_get_plan_derives_fields_and_backfills_skill_tags(self, student):
        from server.app.core.db import ensure_learning_tables

        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours)"
                " VALUES (?, 'CC1', '测试计划', 10)",
                (student,),
            )
            plan_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 预计投入, 验收标准, skill_tags, sort)"
                " VALUES (?, '短期', '补齐 MySQL 与 Docker 部署：完成容器化改造。',"
                " '约 20 小时（4 周内完成）', '□ 完成 MySQL 索引优化；□ 完成 Docker 部署', '[]', 0)",
                (plan_id,),
            )
            conn.commit()
        finally:
            conn.close()

        plan = get_plan(plan_id)
        task = plan["任务"][0]
        assert task["标题"] == "补齐 MySQL 与 Docker 部署"
        assert task["预计小时"] == 20 and task["预计周数"] == 4
        assert task["验收项"] == ["完成 MySQL 索引优化", "完成 Docker 部署"]
        assert {"MySQL", "Docker"}.issubset(set(task["skill_tags"]))

        # 回填结果落库，后续同步画像可直接读取
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT skill_tags FROM learning_tasks WHERE id = ?", (task["id"],)
            ).fetchone()
        finally:
            conn.close()
        assert "MySQL" in json.loads(row["skill_tags"])

    def test_get_plan_marks_mastered_skills_without_sync(self):
        from server.app.core.db import ensure_learning_tables

        sid = _insert_student(("接口测试：熟悉", "pytest：掌握"))
        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours)"
                " VALUES (?, 'CC1', '测试计划', 10)",
                (sid,),
            )
            plan_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 预计投入, 验收标准, skill_tags, sort)"
                " VALUES (?, '短期', '针对接口测试薄弱项，使用 pytest 重新练习接口自动化框架设计。',"
                " '约 6 小时（2 周内完成）', '□ 完成 5 道接口测试题', '[]', 0)",
                (plan_id,),
            )
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 预计投入, 验收标准, skill_tags, sort)"
                " VALUES (?, '短期', '参加 1 次校内竞赛并整理团队协作案例。',"
                " '约 4 小时（2 周内完成）', '□ 产出 1 条量化经历', '[]', 1)",
                (plan_id,),
            )
            conn.commit()
        finally:
            conn.close()

        plan = get_plan(plan_id)
        first, second = plan["任务"]
        assert first["skill_tags"] == []
        assert {"接口测试", "pytest"}.issubset(set(first["已掌握技能"]))
        assert first["技能同步提示"] == "已掌握，画像已有"
        assert second["已掌握技能"] == []
        assert second["技能同步提示"] == "不涉及技能掌握"

    def test_create_plan_persists_structured_fields(self, student, monkeypatch):
        from types import SimpleNamespace

        from server.app.services import learning_plan as lp

        _insert_report(student, [{"阶段": "短期", "行动项": [{"事项": "补齐 MySQL", "依据": ""}]}])

        def fake_refine(seeds, weekly_hours, job_name, *args, **kwargs):
            return SimpleNamespace(
                标题="Java 方向成长计划",
                任务=[SimpleNamespace(
                    阶段="短期",
                    标题="补齐 MySQL 索引",
                    事项="完成 MySQL 索引与慢查询分析练习。",
                    预计投入="",
                    预计小时=12,
                    预计周数=3,
                    验收标准="",
                    验收项=["能独立写出覆盖索引 SQL", "完成一次慢查询排查"],
                    资源起点="MySQL 官方文档",
                )],
            )

        monkeypatch.setattr(lp, "_refine", fake_refine)
        plan = lp.create_plan(student, "CC1", 10)
        task = plan["任务"][0]
        assert task["标题"] == "补齐 MySQL 索引"
        assert task["预计小时"] == 12 and task["预计周数"] == 3
        assert task["预计投入"] == "约 12 小时 · 预计 3 周"
        assert task["验收项"] == ["能独立写出覆盖索引 SQL", "完成一次慢查询排查"]
        assert "MySQL" in task["skill_tags"]


class TestWeakSeedPriority:
    def test_weak_skills_not_truncated_by_report_seeds(self, student):
        _insert_report(student, [{"阶段": "短期", "行动项": [
            {"事项": f"报告任务{i}", "依据": ""} for i in range(10)
        ]}])
        bundle = collect_seeds(student, "CC1", ["Redis"])
        assert bundle["seeds"][0]["事项"].startswith("面试演练薄弱项")
        assert any("Redis" in s["事项"] for s in bundle["seeds"])
        assert len(bundle["seeds"]) <= 8

    def test_fabricated_kb_resource_replaced_with_real_doc(self):
        from server.app.services.learning_plan import _sanitize_resource_start

        fixed = _sanitize_resource_start("知识库中的「数据测试面试题库」", "软件测试")
        assert "测试与运维方向能力要求与成长路径" in fixed
        assert "面试题库" not in fixed
        official = _sanitize_resource_start("MySQL 官方文档", "Java")
        assert official == "MySQL 官方文档"
