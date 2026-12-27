# -*- coding: utf-8 -*-
"""任务→画像同步测试（前端形态改造批次 3，D5）。

覆盖：确定性增量更新（技能追加/依据口径/完整度重算）/ 画像存档版本事件 /
未完成与重复同步的拒绝 / 未映射技能任务的提示。
"""

import json

import pytest

from server.app.core.db import ensure_learning_tables, get_conn
from server.app.services.learning_plan import remove_profile_skill, sync_task_to_profile


PROFILE = json.dumps({
    "姓名": "测试学生", "学历": "本科", "专业": "软件工程",
    "专业技能": ["Java：熟练掌握"], "项目经历": [], "实习经历": ["实习"], "证书清单": [],
    "维度强度": {"抗压能力": "强"}, "竞争力评分": 60, "竞争力理由": "测试",
}, ensure_ascii=False)


def _make_plan_with_done_task(skill_tags: list[str], status: str = "done", job_code: str = ""):
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('测试学生', 'test', ?, 80.0, 60)",
            (PROFILE,),
        )
        student_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours) VALUES (?, ?, '测试计划', 10)",
            (student_id, job_code),
        )
        plan_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
            " VALUES (?, '短期', 'Redis 缓存改造：热点列表接口', '耗时下降 ≥30%', ?, ?)",
            (plan_id, status, json.dumps(skill_tags, ensure_ascii=False)),
        )
        task_id = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()
    return student_id, plan_id, task_id


class TestSyncProfile:
    def test_sync_appends_skill_and_archives(self):
        student_id, _, task_id = _make_plan_with_done_task(["Redis"])
        result = sync_task_to_profile(task_id)
        assert result["synced_skills"] == ["Redis"]
        conn = get_conn()
        try:
            row = conn.execute("SELECT profile_json, completeness FROM students WHERE id = ?", (student_id,)).fetchone()
            profile = json.loads(row["profile_json"])
            # 技能行只存短标签（守"技能名：掌握程度"格式）；任务验收依据落在画像依据
            line = next(s for s in profile["专业技能"] if s.startswith("Redis"))
            assert line == "Redis：计划确认掌握"
            assert any("验收完成" in e and "Redis" in e for e in profile.get("画像依据", []))
            # 完整度重算（专业技能项已覆盖，数值不变即可——断言非空且为数值）
            assert isinstance(row["completeness"], (int, float))
            # 画像存档版本事件（成长序列）
            events = conn.execute(
                "SELECT COUNT(*) FROM profile_history WHERE student_id = ?", (student_id,)
            ).fetchone()[0]
            assert events == 1
        finally:
            conn.close()

    def test_sync_already_known_skill_marks_only(self):
        student_id, _, task_id = _make_plan_with_done_task(["Java"])
        result = sync_task_to_profile(task_id)
        assert result["synced_skills"] == []
        conn = get_conn()
        try:
            profile = json.loads(conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student_id,)
            ).fetchone()["profile_json"])
            assert len(profile["专业技能"]) == 1  # 未重复追加
            archived = conn.execute(
                "SELECT COUNT(*) FROM profile_history WHERE student_id = ?", (student_id,)
            ).fetchone()[0]
            assert archived == 0  # 技能已存在时不写空变更、不产生重复历史
        finally:
            conn.close()

    def test_reject_undone_task(self):
        _, _, task_id = _make_plan_with_done_task(["Redis"], status="pending")
        with pytest.raises(ValueError, match="尚未勾选完成"):
            sync_task_to_profile(task_id)

    def test_reject_duplicate_sync(self):
        _, _, task_id = _make_plan_with_done_task(["Redis"])
        sync_task_to_profile(task_id)
        with pytest.raises(ValueError, match="已同步过画像"):
            sync_task_to_profile(task_id)

    def test_reject_no_skill_mapping(self):
        _, _, task_id = _make_plan_with_done_task([])
        with pytest.raises(ValueError, match="未映射技能"):
            sync_task_to_profile(task_id)

    def test_sync_updates_current_job_match(self):
        from server.app.services.match_store import get_latest_match, save_match_result
        from server.app.services.matching import run_match

        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO jobs (职位名称, 职位编码, 职位描述)"
                " VALUES ('后端开发', 'CC_AUTO', '任职要求：熟悉 Java 与 Redis。')"
            )
            conn.commit()
        finally:
            conn.close()
        student_id, plan_id, task_id = _make_plan_with_done_task(["Redis"], job_code="CC_AUTO")
        before = run_match(student_id, "CC_AUTO")
        conn = get_conn()
        try:
            save_match_result(conn, student_id, "CC_AUTO", "single", before)
        finally:
            conn.close()

        result = sync_task_to_profile(task_id, plan_id=plan_id)
        assert result["match_updated"] is True
        assert result["match"]["previous_total"] == before["总分"]
        assert result["match"]["总分"] > before["总分"]
        assert "当前岗位匹配已更新" in result["提示"]
        latest = get_latest_match(student_id, "CC_AUTO")
        assert latest["id"] == result["match"]["id"]
        assert latest["total"] == result["match"]["总分"]
        assert "Redis" in latest["result"]["技能匹配"]["matched_skills"]


class TestRemoveProfileSkill:
    def test_remove_plan_skill_resets_task_and_evidence(self):
        student_id, _, task_id = _make_plan_with_done_task(["Redis", "Kafka"])
        sync_task_to_profile(task_id)
        conn = get_conn()
        try:
            synced_at = conn.execute(
                "SELECT synced_at FROM learning_tasks WHERE id = ?", (task_id,)
            ).fetchone()["synced_at"]
            assert synced_at
        finally:
            conn.close()

        result = remove_profile_skill(student_id, "redis")
        assert result["removed_skill"] == "Redis"
        assert result["unsynced_tasks"] == [task_id]
        assert "恢复为未记入" in result["提示"]
        conn = get_conn()
        try:
            profile = json.loads(conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student_id,)
            ).fetchone()["profile_json"])
            skills = profile["专业技能"]
            assert not any(s.startswith("Redis") for s in skills)
            assert any(s.startswith("Kafka") for s in skills)
            evidence = profile.get("画像依据", [])
            # 多技能依据行只去掉被移除的技能，其余保留
            assert any("确认掌握技能：Kafka" in e for e in evidence)
            assert not any("确认掌握技能：Redis" in e or "、Redis" in e for e in evidence)
            # 任务恢复未记入，可重新同步；旧画像已存档
            assert conn.execute(
                "SELECT synced_at FROM learning_tasks WHERE id = ?", (task_id,)
            ).fetchone()["synced_at"] == ""
            assert conn.execute(
                "SELECT COUNT(*) FROM profile_history WHERE student_id = ?", (student_id,)
            ).fetchone()[0] == 2
        finally:
            conn.close()

        # 恢复后可再次记入
        again = sync_task_to_profile(task_id)
        assert "Redis" in again["synced_skills"]

    def test_remove_missing_skill_rejected(self):
        student_id, _, _ = _make_plan_with_done_task(["Redis"])
        with pytest.raises(ValueError, match="不存在该技能"):
            remove_profile_skill(student_id, "不存在技能")
        with pytest.raises(ValueError, match="请指定要移除的技能名"):
            remove_profile_skill(student_id, "  ")

    def test_agent_tool_registered_with_confirm(self):
        from server.app.services.agent_tools import TOOLS_BY_NAME

        spec = TOOLS_BY_NAME["remove_profile_skill"]
        assert spec.requires_confirm is True
        assert spec.capability == "write"

    def test_remove_skill_refreshes_current_job_match(self):
        from server.app.services.match_store import get_latest_match, save_match_result
        from server.app.services.matching import run_match

        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO jobs (职位名称, 职位编码, 职位描述)"
                " VALUES ('后端开发', 'CC_AUTO', '任职要求：熟悉 Java 与 Redis。')"
            )
            conn.commit()
        finally:
            conn.close()
        student_id, plan_id, task_id = _make_plan_with_done_task(["Redis"], job_code="CC_AUTO")
        before = run_match(student_id, "CC_AUTO")
        conn = get_conn()
        try:
            save_match_result(conn, student_id, "CC_AUTO", "single", before)
        finally:
            conn.close()
        synced = sync_task_to_profile(task_id, plan_id=plan_id)
        after_sync_total = synced["match"]["总分"]

        result = remove_profile_skill(student_id, "Redis：计划确认掌握")
        assert result["match_updated"] is True
        assert result["match"]["previous_total"] == after_sync_total
        assert result["match"]["总分"] < after_sync_total
        assert "当前岗位匹配已更新" in result["提示"]
        latest = get_latest_match(student_id, "CC_AUTO")
        assert latest["id"] == result["match"]["id"]
        assert "Redis" not in latest["result"]["技能匹配"]["matched_skills"]
