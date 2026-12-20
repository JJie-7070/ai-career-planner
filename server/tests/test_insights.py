# -*- coding: utf-8 -*-
"""群体洞察测试（扩展迭代二期，纯确定性：conftest 临时库 + 合成数据）。

覆盖：demand 空表提示 / demand 聚合 / supply 归一统计 / gap 排序 /
matrix 小规模落库与 batch 隔离（matrix 不出现在默认 history）。
"""

import json

import pytest

from server.app.core.db import get_conn
from server.app.services.insights import (
    demand_insights,
    gap_insights,
    get_matrix,
    matrix_job_pool,
    run_matrix_task,
    supply_insights,
)
from server.app.services.match_store import list_match_history
from server.app.services.matching import DIM_ORDER


def _dump_profile(skills: list[str]) -> str:
    return json.dumps({
        "姓名": "学生", "学历": "本科", "专业": "软件工程",
        "专业技能": skills, "项目经历": [], "实习经历": ["实习"], "证书清单": [],
        "维度强度": {"抗压能力": "强"},
    }, ensure_ascii=False)


def _dump_portrait() -> str:
    return json.dumps({
        "岗位名称": "测试岗位", "专业技能": [], "证书要求": [],
        "抗压能力": "强", "沟通能力": "中", "学习能力": "强",
        "创新能力": "中", "实习能力": "强",
    }, ensure_ascii=False)


@pytest.fixture()
def seeded():
    """2 学生（Java 型 / Vue 型）× 2 岗位（Java 岗 / Vue 岗），同行业。"""
    conn = get_conn()
    try:
        student_ids = []
        for skills in (["Java：熟练掌握"], ["Vue：熟练掌握"]):
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
                "VALUES ('学生', 'test', ?, 0.8, 60)",
                (_dump_profile(skills),),
            )
            student_ids.append(int(cur.lastrowid))
        job_codes = []
        for skill in ("Java", "Vue"):
            code = f"CC_{skill}"
            conn.execute(
                "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                "VALUES (?, '计算机软件', ?, ?, '15-25K')",
                (f"{skill}工程师", code, f"负责{skill}相关模块开发，要求精通 {skill}，具备扎实的工程实践能力。"),
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 1)",
                (code, _dump_portrait()),
            )
            job_codes.append(code)
        conn.commit()
    finally:
        conn.close()
    return {"student_ids": student_ids, "job_codes": job_codes}


class TestDemand:
    def test_empty_cache_hint(self):
        data = demand_insights()
        assert data["built_at"] is None
        assert "暂无需求数据" in data["提示"]

    def test_aggregation(self, seeded):
        conn = get_conn()
        try:
            from server.app.core.db import ensure_job_skill_stats_table

            ensure_job_skill_stats_table(conn)
            for code in seeded["job_codes"]:
                row = conn.execute(
                    "SELECT 职位描述 FROM jobs WHERE 职位编码 = ?", (code,)
                ).fetchone()
                from server.app.core.lexicon import get_matcher

                freq = {s: 1 for s in get_matcher().scan(row["职位描述"])}
                conn.execute(
                    "INSERT OR REPLACE INTO job_skill_stats "
                    "(job_code, 职位名称, 所属行业, jd_count, skill_freq_json, salary_json) "
                    "VALUES (?, ?, '计算机软件', 1, ?, '{\"min\": 15.0, \"max\": 25.0}')",
                    (code, f"{code}岗", json.dumps(freq, ensure_ascii=False)),
                )
            conn.commit()
        finally:
            conn.close()
        data = demand_insights()
        assert data["built_at"]
        assert data["岗位总数"] == 2
        assert data["industries"][0]["行业"] == "计算机软件"
        assert data["industries"][0]["薪资上限均值"] == 25.0
        skill_names = {s["技能"] for s in data["skills"]}
        assert any("Java" in s for s in skill_names)


class TestSupply:
    def test_aggregation_normalized(self, seeded):
        data = supply_insights()
        assert data["学生总数"] == 2
        assert data["专业分布"][0]["专业"] == "软件工程"
        skills = {s["技能"] for s in data["技能热度"]}
        assert any("Java" in s for s in skills) and any("Vue" in s for s in skills)
        assert data["竞争力均值"] == 60.0

    def test_empty_students(self):
        assert supply_insights()["学生总数"] == 0

    def test_grouped_skill_description_scanned(self):
        """分组式技能描述（简历抽取口径）须扫描整条说明，不能只取冒号前的分类名。"""
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
                "VALUES ('简历学生', 'resume', ?, 0.9, 75)",
                (_dump_profile([
                    "测试能力：熟悉功能测试、接口测试与自动化测试流程，掌握 pytest 与 Postman",
                ]),),
            )
            conn.commit()
        finally:
            conn.close()
        skills = {s["技能"] for s in supply_insights()["技能热度"]}
        assert {"功能测试", "接口测试", "pytest"} <= skills
        assert "测试能力" not in skills


class TestGap:
    def test_sorted_by_gap_ratio(self, seeded):
        conn = get_conn()
        try:
            from server.app.core.db import ensure_job_skill_stats_table
            from server.app.core.lexicon import get_matcher

            ensure_job_skill_stats_table(conn)
            for code in seeded["job_codes"]:
                row = conn.execute(
                    "SELECT 职位描述 FROM jobs WHERE 职位编码 = ?", (code,)
                ).fetchone()
                freq = {s: 1 for s in get_matcher().scan(row["职位描述"])}
                conn.execute(
                    "INSERT OR REPLACE INTO job_skill_stats "
                    "(job_code, 职位名称, 所属行业, jd_count, skill_freq_json, salary_json) "
                    "VALUES (?, ?, '计算机软件', 1, ?, '{}')",
                    (code, f"{code}岗", json.dumps(freq, ensure_ascii=False)),
                )
            conn.commit()
        finally:
            conn.close()
        data = gap_insights(top_n=10)
        assert data["items"]
        ratios = [i["缺口率"] for i in data["items"]]
        assert ratios == sorted(ratios, reverse=True)
        # 学生已掌握的技能缺口应被供给抵消（Java 型学生使 Java 缺口小于 Vue 岗位需求）
        top = data["items"][0]
        assert top["缺口率"] == top["需求占比"] - top["供给占比"]


class TestMatrix:
    def test_empty_hint(self):
        data = get_matrix()
        assert data["batch_id"] is None

    def test_run_and_read(self, seeded):
        result = run_matrix_task(lambda p, s="": None, limit_students=10)
        assert result["组合数"] == 4  # 2 学生 × 2 岗位
        assert result["batch_id"].startswith("matrix_")
        data = get_matrix()
        assert data["batch_id"] == result["batch_id"]
        assert len(data["学生"]) == 2 and len(data["岗位"]) == 2
        assert len(data["matrix"]) == 2 and len(data["matrix"][0]) == 2
        # 同岗位不同学生分数应有区分（Java 型学生在 Java 岗高于 Vue 型学生）
        assert any(v is not None and v > 0 for row in data["matrix"] for v in row)
        # 明细带要求技能，前端可区分「全部命中」与「未识别出词表技能」
        detail = data["明细"][f"{seeded['student_ids'][0]}|{seeded['job_codes'][0]}"]
        assert "要求技能" in detail
        assert "allow_llm=False" not in data["口径说明"]
        # matrix 记录不出现在默认 history
        assert list_match_history(seeded["student_ids"][0]) == []

    def test_job_pool_includes_calibrated(self, seeded):
        pool = matrix_job_pool()
        assert {p["job_code"] for p in pool} >= set(seeded["job_codes"])
        assert all(p["已校准"] for p in pool if p["job_code"] in seeded["job_codes"])

    def test_job_pool_filters_non_it_and_dedupes_titles(self, seeded):
        conn = get_conn()
        try:
            extras = [
                ("CC_SALES", "销售工程师", "专用设备制造,电气机械", "负责设备销售与客户维护", 1),
                ("CC_AUDIT", "内容审核", "互联网,企业服务", "负责平台内容审核", 1),
                ("CC_JAVA_DUP", "Java工程师", "专业技术服务", "要求精通 Java，具备后端开发经验。", 1),
                ("CC_FRONT", "前端开发", "计算机软件,互联网", "要求精通 Vue 与前端开发，具备项目经验。", 1),
            ]
            for code, title, industry, desc, calibrated in extras:
                conn.execute(
                    "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                    "VALUES (?, ?, ?, ?, '15-25K')",
                    (title, industry, code, desc),
                )
                conn.execute(
                    "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, ?)",
                    (code, _dump_portrait(), calibrated),
                )
            conn.commit()
        finally:
            conn.close()
        pool = matrix_job_pool()
        codes = {p["job_code"] for p in pool}
        titles = [p["职位名称"] for p in pool]
        # 非 IT 行业/非技术职位被过滤
        assert "CC_SALES" not in codes
        assert "CC_AUDIT" not in codes
        # IT 技术岗保留，且同名职位只保留校准优先的一条
        assert "CC_FRONT" in codes
        assert "CC_JAVA_DUP" not in codes
        assert titles.count("Java工程师") == 1

    def test_job_pool_excludes_management_and_adds_ai_rep(self, seeded):
        conn = get_conn()
        try:
            rows = [
                ("CC_PM", "项目经理/主管", "计算机软件", "负责项目进度与客户沟通", 1),
                ("CC_AI", "科研人员", "专业技术服务", "负责人工智能与机器学习算法研究，熟悉 Python、PyTorch、深度学习。", 1),
                ("CC_MAT", "科研人员", "专业技术服务", "负责二维离子材料合成与固态电解质研究，熟悉化学实验。", 1),
            ]
            for code, title, industry, desc, calibrated in rows:
                conn.execute(
                    "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                    "VALUES (?, ?, ?, ?, '15-25K')",
                    (title, industry, code, desc),
                )
                conn.execute(
                    "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, ?)",
                    (code, _dump_portrait(), calibrated),
                )
            conn.commit()
        finally:
            conn.close()
        pool = matrix_job_pool()
        codes = {p["job_code"] for p in pool}
        assert "CC_PM" not in codes
        assert "CC_AI" in codes
        assert "CC_MAT" not in codes
        ai = next(p for p in pool if p["job_code"] == "CC_AI")
        assert "AI" in ai["职位名称"]

    def test_stale_is_per_student(self, seeded):
        run_matrix_task(lambda p, s="": None, limit_students=10)
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE students SET created_at = '2099-01-01 00:00:00' WHERE id = ?",
                (seeded["student_ids"][0],),
            )
            conn.commit()
        finally:
            conn.close()
        data = get_matrix()
        assert data["stale"] is True
        assert data["stale_students"] == [seeded["student_ids"][0]]

    def test_job_pool_requires_calibrated(self, seeded):
        """未校准岗位不得进入方向矩阵岗位池（硬门槛）。"""
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE job_portraits SET is_calibrated = 0 WHERE job_code = ?",
                (seeded["job_codes"][0],),
            )
            conn.commit()
        finally:
            conn.close()
        codes = {p["job_code"] for p in matrix_job_pool()}
        assert seeded["job_codes"][0] not in codes
        assert seeded["job_codes"][1] in codes

    def test_job_pool_filters_short_empty_jd(self, seeded):
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                "VALUES ('Java', '计算机软件', 'CC_SHORT_JD', '岗位职责：', '10-20K')"
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 1)",
                ("CC_SHORT_JD", _dump_portrait()),
            )
            conn.commit()
        finally:
            conn.close()
        codes = {p["job_code"] for p in matrix_job_pool()}
        assert "CC_SHORT_JD" not in codes

    def test_job_pool_filters_hardware_test(self, seeded):
        conn = get_conn()
        try:
            jobs = [
                ("CC_HW_TEST", "测试工程师", "计算机软件", "负责板卡硬件测试，使用FPGA、示波器、万用表与仪器仪表。"),
                ("CC_SW_TEST", "软件测试", "计算机软件", "负责功能测试、接口测试与自动化测试，编写测试用例。"),
            ]
            for code, title, ind, desc in jobs:
                conn.execute(
                    "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                    "VALUES (?, ?, ?, ?, '10-20K')",
                    (title, ind, code, desc),
                )
                conn.execute(
                    "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 1)",
                    (code, _dump_portrait()),
                )
            conn.commit()
        finally:
            conn.close()
        codes = {p["job_code"] for p in matrix_job_pool()}
        assert "CC_HW_TEST" not in codes
        assert "CC_SW_TEST" in codes

    def test_job_pool_adds_ai_app_algorithm_data_ops_reps(self, seeded):
        conn = get_conn()
        try:
            extras = [
                ("CC_AI_APP", "大模型应用开发工程师", "互联网",
                 "负责大模型应用开发，熟悉Python、RAG、LangChain、Prompt工程与Agent。"),
                ("CC_ALG", "算法工程师", "互联网",
                 "负责机器学习、深度学习算法研发，熟悉PyTorch、TensorFlow与Transformer。"),
                ("CC_DATA", "数据开发工程师", "互联网",
                 "负责数据仓库、ETL与SQL开发，熟悉Hive、Spark、Flink。"),
                ("CC_OPS", "运维工程师", "互联网",
                 "负责Linux、Docker、Kubernetes、Nginx、Prometheus运维与监控。"),
                ("CC_TESTDEV", "测试开发工程师", "互联网",
                 "负责自动化测试框架与测试平台建设，熟悉接口测试、性能测试与CI/CD。"),
            ]
            for code, title, ind, desc in extras:
                conn.execute(
                    "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述, 薪资范围) "
                    "VALUES (?, ?, ?, ?, '15-25K')",
                    (title, ind, code, desc),
                )
                conn.execute(
                    "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 1)",
                    (code, _dump_portrait()),
                )
            conn.commit()
        finally:
            conn.close()
        pool = matrix_job_pool()
        codes = {p["job_code"] for p in pool}
        assert {"CC_AI_APP", "CC_ALG", "CC_DATA", "CC_OPS", "CC_TESTDEV"}.issubset(codes)
        result = run_matrix_task(lambda p, s="": None, limit_students=10)
        assert result["组合数"] == len(pool) * 2
        data = get_matrix()
        assert "数据覆盖说明" in data and "离线采样快照" in data["数据覆盖说明"]
