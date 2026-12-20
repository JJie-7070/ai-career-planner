# -*- coding: utf-8 -*-
"""P2-2 / P2-3 回归：面试跨场趋势、报告版本快照与对比、匹配历史 CSV 导出。"""

import csv
import io
import json

from server.app.core.db import db_conn, get_conn
from server.tests.test_report import _sample_match, _sample_report


class TestReportVersions:
    def _make_report(self):
        from server.app.services.report import save_report

        conn = get_conn()
        try:
            if conn.execute("SELECT 1 FROM students WHERE id = 1").fetchone() is None:
                conn.execute(
                    "INSERT INTO students (id, name, input_type, profile_json, completeness, competitiveness)"
                    " VALUES (1, '测试学生', 'form', '{}', 70, 60)"
                )
                conn.commit()
        finally:
            conn.close()
        report = _sample_report()
        return save_report(1, "J1", report, {"complete": True, "缺失项": []})

    def test_update_creates_snapshot_and_compare(self):
        from server.app.services.report import (
            compare_report_version,
            get_report,
            get_report_version,
            list_report_versions,
            update_report,
        )

        rid = self._make_report()
        assert list_report_versions(rid) == []

        updated, _ = update_report(rid, {"学生概况": "更新后的学生概况：补充了项目经历与实习收获。"})
        assert updated.学生概况.startswith("更新后的学生概况")
        versions = list_report_versions(rid)
        assert len(versions) == 1
        v = versions[0]
        assert v["source"] == "manual_edit" and v["source_label"] == "手动编辑前"

        # 快照保留修改前内容
        detail = get_report_version(rid, v["id"])
        assert detail["report"]["学生概况"] != updated.学生概况
        assert detail["is_current"] is False

        # 再更新一次生成第二个快照（新→旧）
        update_report(rid, {"标题": "新标题"}, source="polish")
        versions2 = list_report_versions(rid)
        assert len(versions2) == 2 and versions2[0]["source"] == "polish"

        cmp = compare_report_version(rid, v["id"])
        changed = {c["section"] for c in cmp["changed_sections"]}
        assert "学生概况" in changed and "标题" in changed
        assert cmp["changed_count"] == len(cmp["changed_sections"])
        assert "匹配分析" in cmp["unchanged_sections"]
        assert get_report(rid)["report"]["学生概况"].startswith("更新后的学生概况")

    def test_invalid_version_returns_none(self):
        from server.app.services.report import compare_report_version, get_report_version

        rid = self._make_report()
        assert get_report_version(rid, 99999) is None
        assert compare_report_version(rid, 99999) is None

    def test_api_endpoints(self):
        from server.app.api.reports import compare_version, version_detail, versions
        from server.app.services.report import update_report

        rid = self._make_report()
        update_report(rid, {"学生概况": "新概况内容用于接口版本对比测试。"})
        listed = versions(rid, None)
        assert listed["report_id"] == rid and len(listed["items"]) == 1
        vid = listed["items"][0]["id"]
        assert version_detail(rid, vid, None)["id"] == vid
        cmp = compare_version(rid, vid, None)
        assert any(c["section"] == "学生概况" for c in cmp["changed_sections"])


class TestInterviewTrends:
    def _seed(self):
        from server.app.services.interview import ensure_interview_tables

        with db_conn() as conn:
            ensure_interview_tables(conn)
            conn.execute(
                "INSERT INTO jobs (职位名称, 职位编码, 职位描述) VALUES ('Java 开发', 'J1', 'x')"
            )
            rows = [
                ("J1", 60, ["MySQL"], {"专业准确性": 50, "表达结构": 60}),
                ("J1", 75, ["MySQL", "Redis"], {"专业准确性": 70, "表达结构": 72}),
                ("J2", 80, ["Redis"], {"专业准确性": 80, "表达结构": 80}),
            ]
            for idx, (code, score, weak, dims) in enumerate(rows):
                overall = {
                    "overall_score": score,
                    "weak_skills": weak,
                    "dimensions": [{"dimension": k, "score": v} for k, v in dims.items()],
                    "summary": "ok",
                }
                conn.execute(
                    "INSERT INTO interview_sessions"
                    " (student_id, job_code, mode, difficulty, status, overall_json, created_at)"
                    " VALUES (1, ?, 'technical', 'standard', 'finished', ?, ?)",
                    (code, json.dumps(overall, ensure_ascii=False), f"2026-01-0{idx + 1} 10:00:00"),
                )
            conn.execute(
                "INSERT INTO interview_sessions"
                " (student_id, job_code, mode, status) VALUES (1, 'J1', 'technical', 'in_progress')"
            )
    def test_trends_aggregation_and_filter(self):
        from server.app.services.interview_analytics import student_interview_trends

        self._seed()
        data = student_interview_trends(1)
        assert data["total"] == 3
        assert [s["overall_score"] for s in data["sessions"]] == [60, 75, 80]
        assert {x["skill"]: x["count"] for x in data["weak_skill_frequency"]} == {"MySQL": 2, "Redis": 2}
        assert data["weak_skill_frequency"][0]["skill"] == "MySQL"  # 同频按技能名稳定排序
        assert data["average_dimensions"]["专业准确性"] == 66.67

        filtered = student_interview_trends(1, "J1")
        assert filtered["total"] == 2
        assert [s["overall_score"] for s in filtered["sessions"]] == [60, 75]


class TestMatchExport:
    def test_csv_export(self):
        from server.app.api.match import match_history_export
        from server.app.services.match_store import save_match_result

        conn = get_conn()
        try:
            if conn.execute("SELECT 1 FROM students WHERE id = 1").fetchone() is None:
                conn.execute(
                    "INSERT INTO students (id, name, input_type, profile_json, completeness, competitiveness)"
                    " VALUES (1, '测试学生', 'form', '{}', 70, 60)"
                )
            conn.execute(
                "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述) VALUES ('Java 开发', '测试公司', 'J1', 'x')"
            )
            result = _sample_match()
            save_match_result(conn, 1, "J1", "single", result)
            conn.commit()
        finally:
            conn.close()

        resp = match_history_export(student_id=1, job_code=None, source=None, limit=200, user=None)
        text = resp.body.decode("utf-8")
        assert text.startswith("\ufeff")
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        assert rows[0][0] == "记录id" and "总分" in rows[0] and "职业技能" in rows[0]
        assert rows[1][2] == "Java 开发" and rows[1][3] == "单次匹配"
        assert rows[1][4] == "62.5" and rows[1][5] == "匹配度中等"
