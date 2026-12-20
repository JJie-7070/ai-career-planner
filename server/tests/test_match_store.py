# -*- coding: utf-8 -*-
"""匹配结果落库与历史查询测试（扩展迭代 P0，纯确定性，conftest 临时库）。"""

import json

import pytest

from server.app.core.db import get_conn
from server.app.services.match_store import (
    delete_by_student,
    get_match_result,
    list_match_history,
    save_match_result,
)


def _sample_result(total: float = 72.5, grade: str = "较匹配") -> dict:
    return {
        "总分": total,
        "匹配等级": grade,
        "weights_used": {"基础要求": 0.2, "职业技能": 0.4, "职业素养": 0.2, "发展潜力": 0.2},
        "dimensions": [{"维度": "职业技能", "得分": 80.0, "证据": []}],
        "技能匹配": {"matched_skills": ["Java"], "missing_skills": ["Redis"], "长尾归一记录": []},
    }


def _save(student_id: int, job_code: str, source: str, total: float, **kwargs) -> int:
    conn = get_conn()
    try:
        return save_match_result(
            conn, student_id, job_code, source, _sample_result(total=total), **kwargs
        )
    finally:
        conn.close()


class TestSaveAndGet:
    def test_roundtrip(self):
        rid = _save(1, "CC0001", "single", 72.5)
        data = get_match_result(rid)
        assert data is not None
        assert data["student_id"] == 1
        assert data["job_code"] == "CC0001"
        assert data["source"] == "single"
        assert data["batch_id"] == ""
        assert data["total"] == 72.5
        assert data["grade"] == "较匹配"
        assert data["weights"]["职业技能"] == 0.4
        assert data["result"]["总分"] == 72.5
        assert data["result"]["技能匹配"]["matched_skills"] == ["Java"]

    def test_result_json_is_valid_json(self):
        rid = _save(1, "CC0001", "single", 60.0)
        data = get_match_result(rid)
        assert json.loads(json.dumps(data["result"]))["匹配等级"] == "较匹配"

    def test_get_missing_returns_none(self):
        assert get_match_result(999999999) is None


class TestHistoryFilters:
    def test_matrix_excluded_by_default(self):
        _save(1, "CC0001", "single", 70.0)
        _save(1, "CC0002", "compare", 65.0)
        _save(1, "CC0003", "matrix", 99.0, batch_id="101")
        items = list_match_history(1)
        assert {i["source"] for i in items} == {"single", "compare"}

    def test_matrix_visible_when_explicit(self):
        _save(1, "CC0003", "matrix", 99.0, batch_id="101")
        items = list_match_history(1, source="matrix")
        assert len(items) == 1
        assert items[0]["batch_id"] == "101"

    def test_filter_by_job_code_and_source(self):
        _save(1, "CC0001", "single", 70.0)
        _save(1, "CC0002", "single", 66.0)
        _save(1, "CC0001", "compare", 71.0)
        items = list_match_history(1, job_code="CC0001")
        assert len(items) == 2
        items = list_match_history(1, source="compare")
        assert len(items) == 1 and items[0]["job_code"] == "CC0001"

    def test_limit_orders_desc(self):
        for i in range(5):
            _save(1, f"CC000{i}", "single", 60.0 + i)
        items = list_match_history(1, limit=3)
        assert len(items) == 3
        assert items[0]["total"] == 64.0

    def test_empty_student(self):
        assert list_match_history(424242) == []

    def test_student_isolation(self):
        _save(1, "CC0001", "single", 70.0)
        assert list_match_history(2) == []


class TestCascadeDelete:
    def test_delete_by_student_clears_history(self):
        _save(1, "CC0001", "single", 70.0)
        _save(1, "CC0002", "compare", 65.0)
        _save(2, "CC0001", "single", 80.0)
        conn = get_conn()
        try:
            delete_by_student(conn, 1)
            conn.commit()
        finally:
            conn.close()
        assert list_match_history(1) == []
        assert len(list_match_history(2)) == 1
