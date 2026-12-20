# -*- coding: utf-8 -*-
"""多岗位对比测试（扩展迭代一期B，纯确定性：conftest 临时库 + 词表内合成学生）。

覆盖：权重预设归一 / run_compare_task 进度与逐条落库 / 单岗位异常隔离 /
history(source='compare') 可见。不调 LLM（学生技能全部命中词表 → 无长尾兜底）。
"""

import json

import pytest

from server.app.core.db import get_conn
from server.app.services.match_compare import run_compare_task
from server.app.services.match_store import list_match_history
from server.app.services.matching import DIM_ORDER, WEIGHT_PRESETS, normalize_weights


def _dump_profile(skills: list[str]) -> str:
    return json.dumps({
        "姓名": "对比测试学生", "学历": "本科", "专业": "软件工程",
        "专业技能": skills, "项目经历": [], "实习经历": [], "证书清单": [],
        "维度强度": {"抗压能力": "中", "沟通能力": "中", "学习能力": "强"},
    }, ensure_ascii=False)


def _dump_portrait() -> str:
    return json.dumps({
        "岗位名称": "测试岗位", "专业技能": [], "证书要求": [],
        "抗压能力": "强", "沟通能力": "中", "学习能力": "强",
        "创新能力": "中", "实习能力": "强",
    }, ensure_ascii=False)


@pytest.fixture()
def seeded():
    """合成数据：1 个词表内学生 + 3 个岗位（JD 各含不同词表技能，无长尾 LLM）。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
            "VALUES ('对比测试学生', 'test', ?, 0, 0)",
            (_dump_profile(["Java：熟练掌握"]),),
        )
        student_id = int(cur.lastrowid)
        job_codes = []
        for i, skill in enumerate(["Java", "Vue", "Linux"]):
            code = f"CC{i:04d}"
            conn.execute(
                "INSERT INTO jobs (职位名称, 所属行业, 职位编码, 职位描述) VALUES (?, '测试行业', ?, ?)",
                (f"{skill}工程师", code, f"要求精通 {skill}，熟悉相关技术栈。"),
            )
            conn.execute(
                "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 1)",
                (code, _dump_portrait()),
            )
            job_codes.append(code)
        conn.commit()
    finally:
        conn.close()
    return {"student_id": student_id, "job_codes": job_codes}


class TestWeightPresets:
    def test_presets_normalized(self):
        for name, weights in WEIGHT_PRESETS.items():
            normalized = normalize_weights(weights)
            assert abs(sum(normalized.values()) - 1) < 1e-6
            assert set(normalized.keys()) == set(DIM_ORDER)

    def test_presets_differ_from_each_other(self):
        assert WEIGHT_PRESETS["重技能"]["职业技能"] > WEIGHT_PRESETS["均衡"]["职业技能"]
        assert WEIGHT_PRESETS["重潜力"]["发展潜力"] > WEIGHT_PRESETS["均衡"]["发展潜力"]


class TestRunCompareTask:
    def test_progress_and_order(self, seeded):
        progress_log: list[tuple[int, str]] = []
        result = run_compare_task(
            seeded["student_id"], seeded["job_codes"], None, lambda p, s="": progress_log.append((p, s))
        )
        assert result["student_id"] == seeded["student_id"]
        assert [it["job_code"] for it in result["items"]] == seeded["job_codes"]
        assert all("result" in it and "error" not in it for it in result["items"])
        # 进度按岗位数真实推进且单调
        values = [p for p, _ in progress_log]
        assert values == sorted(values) and values[0] == 5 and values[-1] == 95

    def test_each_result_persisted_as_compare(self, seeded):
        result = run_compare_task(
            seeded["student_id"], seeded["job_codes"], None, lambda p, s="": None
        )
        items = list_match_history(seeded["student_id"], source="compare")
        assert len(items) == 3
        assert {i["job_code"] for i in items} == set(seeded["job_codes"])
        for it, saved in zip(result["items"], items):
            assert it["match_result_id"] in {i["id"] for i in items}
        # compare 记录出现在默认历史中
        assert len(list_match_history(seeded["student_id"])) == 3

    def test_scores_differ_across_jobs(self, seeded):
        """不同技能要求的岗位总分应拉开（区分度前置结论的回归锚点）。"""
        result = run_compare_task(
            seeded["student_id"], seeded["job_codes"], None, lambda p, s="": None
        )
        totals = [it["result"]["总分"] for it in result["items"]]
        assert max(totals) - min(totals) >= 5

    def test_single_job_failure_isolated(self, seeded):
        """含不存在岗位时该条记 error，其余岗位继续。"""
        codes = seeded["job_codes"][:2] + ["CC_NOT_EXIST"]
        result = run_compare_task(seeded["student_id"], codes, None, lambda p, s="": None)
        statuses = [("error" in it, it.get("job_code")) for it in result["items"]]
        assert statuses[2][0] is True and statuses[2][1] == "CC_NOT_EXIST"
        assert not statuses[0][0] and not statuses[1][0]
