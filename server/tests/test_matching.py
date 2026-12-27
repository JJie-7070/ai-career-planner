# -*- coding: utf-8 -*-
"""匹配引擎确定性逻辑单测（SubTask 5.1/5.2，不调 LLM / RAG）。"""

import pytest

from server.app.core.lexicon import get_matcher
from server.app.services.matching import (
    extract_job_requirements,
    extract_student_skills,
    normalize_weights,
    score_basic_requirements,
    score_soft_skills,
    score_vocational_skills,
)


@pytest.fixture(scope="module")
def matcher():
    return get_matcher()


class TestLexiconMatcher:
    def test_scan_distinguishes_java_javascript(self, matcher):
        hits = matcher.scan("熟悉 Java，了解 JavaScript")
        assert "Java" in hits and "JavaScript" in hits

    def test_scan_no_false_positive(self, matcher):
        # "JavaScript" 不应误报 "Java"（词边界）
        assert "Java" not in matcher.scan("精通 JavaScript")

    def test_scan_overlap_keeps_longest(self, matcher):
        # "Spring Boot" 文本同时命中 Spring 与 Spring Boot，重叠去重只保留更具体的
        hits = matcher.scan("熟练掌握Spring Boot")
        assert "Spring Boot" in hits
        assert "Spring" not in hits

    def test_match_name_exact_and_alias(self, matcher):
        assert matcher.match_name("Java") == "Java"
        assert matcher.match_name("JS") == "JavaScript"
        assert matcher.match_name("springboot") == "Spring Boot"

    def test_match_name_unknown(self, matcher):
        assert matcher.match_name("未知技能XYZ") is None

    def test_match_name_version_suffix(self, matcher):
        assert matcher.match_name("Vue3") == "Vue"
        assert matcher.match_name("LangChain") == "LangChain"
        assert matcher.match_name("Prompt 设计") == "Prompt工程"

    def test_direction_level_skill_scan(self, matcher):
        # 方向级技能：JD 以"Web前端页面开发"泛指方向而不点名框架时，应命中"前端开发"
        hits = matcher.scan("负责公司项目Web前端页面的设计和开发、测试、优化工作")
        assert "前端开发" in hits

    def test_direction_level_skill_match_name(self, matcher):
        assert matcher.match_name("前端开发") == "前端开发"
        assert matcher.match_name("Web前端页面开发") == "前端开发"

    def test_regex_alias_stats_and_match(self, matcher):
        # 含正则别名（c\+\+）的技能可被文本扫描命中（与 skill_match_pattern 口径对齐）
        assert "C++" in matcher.scan("熟练使用 C++ 开发")
        assert matcher.match_name("C++") == "C++"

    def test_deep_learning_aliases(self, matcher):
        assert "深度学习" in matcher.scan("熟悉 CNN/Transformer 常用结构")
        assert "深度学习" in matcher.scan("ResNet18 经 INT8 量化")

    def test_react_pattern_not_confused_with_react_framework(self, matcher):
        # ReAct 是 Agent 推理模式，不是前端 React 框架
        assert "React" not in matcher.scan("理解ReAct、Plan-and-Execute、多Agent协作")
        assert "React" in matcher.scan("熟悉 React 与 Vue3 前端开发")
        assert matcher.match_name("ReAct") is None
        assert matcher.match_name("React") == "React"


class TestNormalizeWeights:
    def test_default(self):
        assert normalize_weights(None) == {"基础要求": 0.2, "职业技能": 0.4, "职业素养": 0.2, "发展潜力": 0.2}

    def test_custom_normalized(self):
        w = normalize_weights({"基础要求": 0.4, "职业技能": 0.4, "职业素养": 0.4, "发展潜力": 0.4})
        assert abs(sum(w.values()) - 1) < 1e-6
        assert all(abs(v - 0.25) < 1e-6 for v in w.values())

    def test_invalid_falls_back(self):
        assert normalize_weights({"基础要求": -1}) == normalize_weights(None)
        assert normalize_weights({"无关": 1}) == normalize_weights(None)


def _profile(skills, intern=True):
    return {
        "学历": "本科",
        "专业技能": skills,
        "证书清单": ["CET-4"],
        "项目经历": ["项目A：后端开发"],
        "实习经历": ["某公司：实习"] if intern else [],
        "维度强度": {"抗压能力": "强", "沟通能力": "中", "学习能力": "强", "创新能力": "弱", "实习能力": "强"},
        "维度依据": {},
    }


class TestStudentSkillExtraction:
    def test_matched_and_unmatched(self, matcher):
        matched, unmatched = extract_student_skills(_profile(["Java：熟练", "LangChain：了解", "量子计算：了解"]), matcher)
        assert "Java" in matched and matched["Java"] == "Java：熟练"
        assert "LangChain" in matched
        assert "量子计算：了解" in unmatched

    def test_grouped_skill_item_scans_description(self, matcher):
        matched, unmatched = extract_student_skills(
            _profile(["数据库与中间件：熟悉 MySQL、Redis，了解 RabbitMQ", "前端基础：熟练掌握 HTML5、CSS3、JavaScript"]),
            matcher,
        )
        assert {"MySQL", "Redis", "RabbitMQ", "HTML5", "CSS3", "JavaScript", "HTML", "CSS"}.issubset(matched)
        assert not unmatched

    def test_skills_from_projects(self, matcher):
        p = _profile([])
        p["项目经历"] = ["项目A：基于 Redis 的缓存设计"]
        matched, _ = extract_student_skills(p, matcher)
        assert "Redis" in matched


class TestBasicRequirements:
    def test_no_requirement_full_score(self):
        r = score_basic_requirements("负责前端页面开发", _profile([]))
        assert r["score"] == 100.0

    def test_edu_match(self):
        r = score_basic_requirements("要求本科及以上学历，3 年以上经验", _profile([], intern=True))
        edu = next(d for d in r["details"] if d["项"] == "学历")
        exp = next(d for d in r["details"] if d["项"] == "经验年限")
        assert edu["得分"] == 100.0
        assert exp["得分"] == 50.0  # 应届 + 有实习

    def test_edu_gap(self):
        r = score_basic_requirements("要求硕士学历", _profile([]))
        edu = next(d for d in r["details"] if d["项"] == "学历")
        assert edu["得分"] == 30.0

    def test_experience_requirement_with_words_between_year_and_experience(self):
        r = score_basic_requirements(
            "2年以上后端或全栈开发经验，其中至少1年大模型或AI应用开发经验",
            _profile([], intern=True),
        )
        exp = next(d for d in r["details"] if d["项"] == "经验年限")
        assert exp["得分"] == 50.0
        assert "2 年经验" in exp["说明"]


class TestVocationalSkills:
    def test_ratio(self, matcher):
        jd = "要求熟悉 Java 和 Python，有分布式经验"
        matched, _ = extract_student_skills(_profile(["Java：熟练"]), matcher)
        r = score_vocational_skills(jd, matched, [], matcher)
        # required 应含 Java/Python/分布式；学生仅 Java → 1/3
        assert "Java" in r["matched_skills"]
        assert "Python" in r["missing_skills"]
        assert abs(r["score"] - 100 * len(r["matched_skills"]) / len(r["required_skills"])) < 0.1

    def test_empty_required_low_confidence(self, matcher):
        r = score_vocational_skills("负责行政后勤支持", _profile(["Java：熟练"]), [], matcher)
        assert r["score"] == 30.0
        assert "未识别到明确技能要求" in r["summary"]


class TestSoftSkills:
    def test_job_unclear_uses_student_strength(self):
        r = score_soft_skills({"抗压能力": "岗位未明确说明"}, _profile([]), ["抗压能力"], "职业素养")
        assert r["score"] == 100.0  # 学生维度强度=强，不再统一按中性 50 分

    def test_by_student_level(self):
        r = score_soft_skills({"抗压能力": "需要较强的抗压能力"}, _profile([]), ["抗压能力"], "职业素养")
        assert r["score"] == 100.0  # 学生维度强度=强


class TestJobRequirementGroups:
    def test_any_of_languages_satisfied_by_one(self, matcher):
        jd = "熟悉掌握但不限于JAVA/Python/JS/HTML/GO/C/C++/C#等编程语言中的一种或数种"
        matched, _ = extract_student_skills(_profile(["Java：熟练"]), matcher)
        r = score_vocational_skills(jd, matched, [], matcher)
        assert r["requirement_groups"][0]["类型"] == "任一"
        assert r["score"] == 100.0
        assert r["missing_skills"] == []
        assert r["matched_skills"] == ["Java"]

    def test_title_core_skill_missing_discounts_vocational(self, matcher):
        jd = "熟悉掌握但不限于JAVA/Python/JS/HTML/GO/C/C++/C#等编程语言中的一种或数种"
        matched, _ = extract_student_skills(
            _profile(["JavaScript：熟练", "HTML：熟练"]), matcher
        )
        r = score_vocational_skills(jd, matched, [], matcher, job_title="Java")
        assert r["score"] == 40.0
        assert "Java" in r["missing_skills"]
        assert r["核心技能未命中"] == ["Java"]
        # 命中岗位标题核心技能时不受影响
        r2 = score_vocational_skills(jd, {"Java": "熟练"}, [], matcher, job_title="Java")
        assert r2["score"] == 100.0

    def test_at_least_one_language_group(self, matcher):
        jd = "熟悉Go/Java/Rust至少一门"
        matched, _ = extract_student_skills(_profile(["Go：熟练"]), matcher)
        r = score_vocational_skills(jd, matched, [], matcher)
        assert len(r["requirement_groups"]) == 1
        assert r["requirement_groups"][0]["类型"] == "任一"
        assert r["missing_skills"] == []
        assert r["score"] == 100.0

    def test_major_clause_not_skill_and_etc_enumeration_any_of(self, matcher):
        jd = (
            "任职要求：1、本科及以上学历，自然语言处理、机器学习、人工智能等相关专业；"
            "2、熟练使用TensorFlow、PyTorch等深度学习框架"
        )
        req = extract_job_requirements(jd, matcher)
        groups = req["groups"]
        flat = [s for g in groups for s in g["技能"]]
        assert "机器学习" not in flat and "NLP" not in flat
        assert any(g["类型"] == "任一" and {"TensorFlow", "PyTorch"}.issubset(set(g["技能"])) for g in groups)

    def test_compound_test_enumeration(self, matcher):
        jd = "主要负责功能、数据或接口等相关测试工作"
        r = score_vocational_skills(jd, {"功能测试": "熟悉", "接口测试": "熟悉"}, [], matcher)
        assert {"功能测试", "数据测试", "接口测试"}.issubset(set(r["required_skills"]))
        assert "数据测试" in r["missing_skills"]
        assert r["score"] == 66.7

    def test_bonus_skill_not_in_required_denominator(self, matcher):
        jd = "要求熟悉 Java；了解分布式经验优先"
        r = score_vocational_skills(jd, {"Java": "熟练"}, [], matcher)
        assert r["score"] == 100.0
        assert "分布式" in r["bonus_skills"]
        assert "分布式" not in r["required_skills"]

    def test_education_ignores_mentor_bio(self):
        r = score_basic_requirements("导师王大伟博士，讲席教授。岗位要求本科及以上学历。", _profile([]))
        edu = next(d for d in r["details"] if d["项"] == "学历")
        assert edu["得分"] == 100.0
        assert "博士" not in edu["说明"]

    def test_certificate_title_not_treated_as_skill(self, matcher):
        p = _profile([])
        p["证书清单"] = ["软考中级（系统集成项目管理工程师）"]
        matched, _ = extract_student_skills(p, matcher)
        assert "项目管理" not in matched
