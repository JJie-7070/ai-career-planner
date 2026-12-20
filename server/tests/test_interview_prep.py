# -*- coding: utf-8 -*-
"""面试准备包测试（扩展迭代三期 3.2，纯确定性：LLM 生成部分不测）。

覆盖：候选外技能分组剔除留痕 / 类别校正 / 准备度评分 /
要点覆盖判定 / 速览卡提炼。
"""

from server.app.models.advice import InterviewGroup, InterviewPrepDraft
from server.app.services.interview_prep import _is_covered, filter_and_score_prep


def _draft_ctx(matched, missing, groups, required=None):
    from server.app.models.advice import InterviewPrepDraft

    draft = InterviewPrepDraft(
        自我介绍="完整版自我介绍",
        自我介绍精简="30 秒精简版",
        分组=groups,
        反问面试官=["团队技术栈", "培养机制"],
    )
    return {
        "draft": draft,
        "matched": matched,
        "missing": missing,
        "kb_sources": ["docs/knowledge/09-技术面试准备指南.md"],
        "职位名称": "Java 工程师",
        "match": {
            "总分": 68.0, "匹配等级": "匹配度中等",
            "技能匹配": {
                "required_skills": required or (matched + missing),
                "matched_skills": matched, "missing_skills": missing,
            },
        },
        "latest": None,
    }


class TestFilterAndScore:
    def test_outside_menu_group_rejected(self):
        ctx = _draft_ctx(
            matched=["Java"], missing=["Redis"],
            groups=[
                InterviewGroup(技能="Java", 问题=[], 应对策略=""),
                InterviewGroup(技能="Docker", 问题=[], 应对策略=""),  # 菜单外
            ],
        )
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert [g["技能"] for g in out["prep"]["分组"]] == ["Java"]
        assert any("Docker" in t for t in out["prep"]["过滤留痕"])

    def test_category_corrected_by_match(self):
        ctx = _draft_ctx(
            matched=["Java"], missing=["Redis"],
            groups=[
                InterviewGroup(技能="Redis", 类别="已掌握", 问题=[], 应对策略=""),
            ],
        )
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert out["prep"]["分组"][0]["类别"] == "缺失"

    def test_readiness_ratio(self):
        ctx = _draft_ctx(matched=["Java"], missing=["Redis", "Linux"], groups=[], required=["Java", "Redis", "Linux"])
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert out["prep"]["准备度"] == round(1 / 3 * 100, 1)

    def test_no_required_skills_zero(self):
        ctx = _draft_ctx(matched=[], missing=[], groups=[], required=[])
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert out["prep"]["准备度"] == 0.0


class TestDegradedMenu:
    """降级口径（menu_source=jd_portrait）：JD 原文信号菜单 + AI 类别判断。"""

    def _degraded_ctx(self, groups):
        ctx = _draft_ctx(matched=[], missing=[], groups=groups)
        ctx["menu"] = ["Web前端页面开发", "前后端联调"]
        ctx["menu_source"] = "jd_portrait"
        return ctx

    def test_groups_kept_and_readiness_by_ai_categories(self):
        ctx = self._degraded_ctx([
            InterviewGroup(技能="Web前端页面开发", 类别="缺失", 问题=[], 应对策略="诚实承认+学习路径"),
            InterviewGroup(技能="前后端联调", 类别="已掌握", 问题=[], 应对策略=""),
        ])
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert [g["技能"] for g in out["prep"]["分组"]] == ["Web前端页面开发", "前后端联调"]
        # 降级口径下类别信任 LLM 判断，不被匹配结果强制改写
        assert out["prep"]["分组"][0]["类别"] == "缺失"
        assert out["prep"]["准备度"] == 50.0
        assert "JD 原文" in out["prep"]["菜单口径"]

    def test_invalid_category_converged_to_missing(self):
        ctx = self._degraded_ctx([
            InterviewGroup(技能="前后端联调", 类别="待定", 问题=[], 应对策略=""),
        ])
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert out["prep"]["分组"][0]["类别"] == "缺失"
        assert out["prep"]["准备度"] == 0.0

    def test_outside_menu_still_rejected(self):
        ctx = self._degraded_ctx([
            InterviewGroup(技能="Docker", 类别="已掌握", 问题=[], 应对策略=""),
        ])
        out = filter_and_score_prep(ctx, 1, "CC1")
        assert out["prep"]["分组"] == []
        assert out["prep"]["准备度"] == 0.0


class TestJdSignalMenu:
    def test_prefix_and_dedup(self):
        from server.app.services.interview_prep import _jd_signal_menu

        portrait = {
            "专业技能": [
                "Web前端页面开发：负责公司项目web前端页面的设计和开发",
                "前端架构落地实施：参与前端架构在项目中的落地",
                "Web前端页面开发：重复条目应去重",
                "：冒号前无名称应跳过",
                "超长条目前缀" + "x" * 30 + "：应跳过",
            ]
        }
        assert _jd_signal_menu(portrait) == ["Web前端页面开发", "前端架构落地实施"]

    def test_fallback_key(self):
        from server.app.services.interview_prep import _jd_signal_menu

        assert _jd_signal_menu({"专业技能要求": ["前后端联调：配合后端开发"]}) == ["前后端联调"]
        assert _jd_signal_menu({}) == []


class TestCoverage:
    def test_exact_substring_covered(self):
        assert _is_covered("解释索引的B+树结构", "我觉得索引底层是B+树结构，还有聚簇索引")

    def test_unrelated_not_covered(self):
        assert not _is_covered("说明事务隔离级别的四种级别", "我平时喜欢用 Java 写后端接口")

    def test_empty_inputs(self):
        assert not _is_covered("", "答案")
        assert not _is_covered("要点", "")


class TestCheatsheet:
    def test_extract_cheatsheet_fields(self):
        """速览卡提炼：必考题取已掌握分组前 N 题 + 应对话术 + 反问。"""
        from server.app.services.interview_prep import extract_cheatsheet

        ctx = _draft_ctx(
            matched=["Java"], missing=["Redis"],
            groups=[
                InterviewGroup(
                    技能="Java", 类别="已掌握",
                    问题=[{"问题": "HashMap 原理", "考察点": "集合", "参考要点": ["数组+链表", "红黑树"]}],
                    应对策略="",
                ),
                InterviewGroup(
                    技能="Redis", 类别="缺失", 问题=[], 应对策略="承认不足并说明学习路径",
                ),
            ],
        )
        prep = filter_and_score_prep(ctx, 1, "CC1")["prep"]
        sheet = extract_cheatsheet(prep, top_n=5)
        assert sheet["必考题"][0]["问题"] == "HashMap 原理"
        assert sheet["应对话术"] and "学习路径" in sheet["应对话术"][0]
        assert sheet["反问面试官"] == ["团队技术栈", "培养机制"]
        assert sheet["自我介绍精简"] == "30 秒精简版"
