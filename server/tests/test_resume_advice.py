# -*- coding: utf-8 -*-
"""简历优化建议测试（扩展迭代三期 3.1，纯确定性：LLM 部分不测）。"""

from server.app.services.resume_advice import build_gap_items

from server.tests.test_report import _sample_match


def _profile(projects=None, certs=None, interns=None, skills=None):
    return {
        "专业技能": skills or ["Java：熟练掌握"],
        "项目经历": projects if projects is not None else ["项目A", "项目B"],
        "证书清单": certs if certs is not None else ["CET-6"],
        "实习经历": interns if interns is not None else ["某公司 Java 实习"],
    }


class TestGapItems:
    def test_missing_skills_flagged(self):
        gaps = build_gap_items(_sample_match(), _profile())
        missing = [g for g in gaps if g.类型 == "缺失技能"]
        assert {g.内容 for g in missing} == {"MySQL", "Redis"}
        assert all("命中 1/3" in g.依据 for g in missing)

    def test_complete_profile_no_secondary_gaps(self):
        gaps = build_gap_items(_sample_match(), _profile())
        types = {g.类型 for g in gaps}
        assert not types & {"项目经历", "证书", "实习"}

    def test_weak_project_count(self):
        gaps = build_gap_items(_sample_match(), _profile(projects=["只有一项"]))
        assert any(g.类型 == "项目经历" and "1 个" in g.内容 for g in gaps)

    def test_no_cert_and_no_intern(self):
        gaps = build_gap_items(_sample_match(), _profile(certs=[], interns=[]))
        assert any(g.类型 == "证书" for g in gaps)
        assert any(g.类型 == "实习" for g in gaps)

    def test_no_missing_skills_only_secondary(self):
        match = _sample_match()
        match["技能匹配"]["missing_skills"] = []
        gaps = build_gap_items(match, _profile(projects=[]))
        assert [g.类型 for g in gaps] == ["项目经历"]
