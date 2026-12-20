# -*- coding: utf-8 -*-
"""成长资源包测试（扩展迭代一期A，纯确定性不调 LLM）。

覆盖：方向桶映射 / 画像回落 / 候选去重与上限 / 理由回填与剔除留痕 /
completeness 新规则 / docx 新节 / 旧格式报告兼容。
conftest 提供空业务库（kb_chunks 无嵌入 → 检索层自动跳过）。
"""

from docx import Document
import io
import json

from server.app.models.report import CareerReport, GrowthResourcePack, ResourceReason
from server.app.services import kb_resources as kbres
from server.app.services.docx_export import export_docx
from server.app.services.report import check_completeness

from server.tests.test_report import _sample_match, _sample_report


# ---------- 方向桶映射 ----------


class TestMapDirections:
    def test_backend_skills(self):
        hit = kbres.map_directions(["MySQL", "Redis", "Spring Boot"])
        assert list(hit.keys()) == ["后端开发"]
        assert set(hit["后端开发"]) == {"MySQL", "Redis", "Spring Boot"}

    def test_frontend_and_cross_direction(self):
        hit = kbres.map_directions(["Vue", "Python"])
        assert "前端开发" in hit and "算法与数据" in hit

    def test_unknown_skill_no_match(self):
        assert kbres.map_directions(["量子计算"]) == {}

    def test_alias_lowercase(self):
        assert "前端开发" in kbres.map_directions(["vue3"])
        assert "后端开发" in kbres.map_directions(["springboot"])


# ---------- 画像缺口回落 ----------


class TestFallbackDocs:
    def test_no_intern_no_cert_weak_project(self):
        docs = kbres.fallback_docs({"实习经历": [], "证书清单": [], "项目经历": []})
        prefixes = [p for p, _ in docs]
        assert prefixes == ["07", "06", "08"]

    def test_full_profile_no_fallback(self):
        profile = {
            "实习经历": ["某公司实习"],
            "证书清单": ["CET-6"],
            "项目经历": ["项目A", "项目B"],
        }
        assert kbres.fallback_docs(profile) == []


# ---------- 候选构建（conftest 空库：无嵌入，检索层跳过） ----------


class TestBuildCandidates:
    def test_direction_doc_selected_for_missing_skills(self):
        pack = kbres.build_resource_candidates(_sample_match(), {})
        prefixes = [r.文档 for r in pack.推荐]
        assert "03" in prefixes  # MySQL/Redis → 后端开发 → 03
        item = next(r for r in pack.推荐 if r.文档 == "03")
        assert item.方向 == "后端开发"
        assert "MySQL" in item.锚定短板 and "Redis" in item.锚定短板
        assert item.文档名  # 展示名已解析（静态兜底表）

    def test_profile_fallbacks_included(self):
        match = _sample_match()
        pack = kbres.build_resource_candidates(match, {"实习经历": [], "证书清单": [], "项目经历": []})
        prefixes = [r.文档 for r in pack.推荐]
        assert {"07", "06", "08"} <= set(prefixes)

    def test_cap_five(self):
        match = _sample_match()
        match["技能匹配"]["missing_skills"] = [
            "Java", "Vue", "Python", "Linux", "MySQL", "Redis", "Docker", "Spark",
        ]
        pack = kbres.build_resource_candidates(match, {})
        assert pack.候选数 >= 4
        assert len(pack.推荐) <= 5

    def test_no_skills_empty_pack(self):
        match = _sample_match()
        match["技能匹配"] = {
            "required_skills": [], "matched_skills": [], "missing_skills": [], "长尾归一记录": [],
        }
        # 画像完整（无缺口）且无技能信号 → 空 pack
        full_profile = {"实习经历": ["实习A"], "证书清单": ["CET-6"], "项目经历": ["项目A", "项目B"]}
        pack = kbres.build_resource_candidates(match, full_profile)
        assert pack.候选数 == 0 and pack.推荐 == []

    def test_no_skills_with_gaps_still_fallback(self):
        match = _sample_match()
        match["技能匹配"] = {
            "required_skills": [], "matched_skills": [], "missing_skills": [], "长尾归一记录": [],
        }
        pack = kbres.build_resource_candidates(match, {"实习经历": []})
        assert pack.候选数 > 0  # 无技能信号但画像有缺口 → 回落文档生效

    def test_single_direction_fills_specific_generic_doc(self):
        full_profile = {"实习经历": ["实习A"], "证书清单": ["CET-6"], "项目经历": ["项目A", "项目B"]}
        pack = kbres.build_resource_candidates(_sample_match(), full_profile)
        assert pack.候选数 == len(pack.推荐) == 2
        assert [r.文档 for r in pack.推荐] == ["03", "01"]
        gen = next(r for r in pack.推荐 if r.文档 == "01")
        assert "行业趋势" in gen.锚定短板
        kbres.merge_reasons(pack, [])
        assert "通用成长参考" not in gen.推荐理由
        assert "行业趋势" in gen.推荐理由


# ---------- 理由回填与剔除留痕 ----------


class TestMergeReasons:
    def _pack(self) -> GrowthResourcePack:
        return GrowthResourcePack(
            候选数=2,
            推荐=[
                kbres.ResourceItem(文档="03", 文档名="后端开发方向能力要求与成长路径", 方向="后端开发", 锚定短板=["MySQL"]),
                kbres.ResourceItem(文档="07", 文档名="实习策略与求职时间线", 方向="通用", 锚定短板=["暂无实习经历"]),
            ],
        )

    def test_reason_backfill_by_doc(self):
        pack = kbres.merge_reasons(
            self._pack(),
            [ResourceReason(文档="03", 推荐理由="补齐数据库与缓存技能")],
        )
        assert pack.推荐[0].推荐理由 == "补齐数据库与缓存技能"
        assert pack.推荐[1].推荐理由  # 缺省走默认模板
        assert "MySQL" in pack.推荐[1].推荐理由 or "实习" in pack.推荐[1].推荐理由

    def test_outside_menu_doc_rejected_with_trace(self):
        pack = kbres.merge_reasons(
            self._pack(),
            [
                ResourceReason(文档="03", 推荐理由="合理的理由"),
                ResourceReason(文档="99", 推荐理由="编造的文档"),
            ],
        )
        assert pack.推荐[0].推荐理由 == "合理的理由"
        assert any("99" in t for t in pack.过滤留痕)
        assert all(r.文档 != "99" for r in pack.推荐)

    def test_default_reason_anchors_gaps(self):
        pack = kbres.merge_reasons(self._pack(), [])
        assert "MySQL" in pack.推荐[0].推荐理由

    def test_empty_pack_passthrough(self):
        pack = kbres.merge_reasons(GrowthResourcePack(), [ResourceReason(文档="01", 推荐理由="x")])
        assert pack.推荐 == [] and pack.过滤留痕 == []


# ---------- completeness 新规则 ----------


class TestCompletenessRule:
    def test_default_pack_no_issue(self):
        result = check_completeness(_sample_report())
        assert result["complete"], result["缺失项"]

    def test_candidates_without_recommendations_flagged(self):
        r = _sample_report()
        r.成长资源包 = GrowthResourcePack(候选数=3, 推荐=[])
        result = check_completeness(r)
        assert not result["complete"]
        assert any("成长资源包" in i for i in result["缺失项"])

    def test_candidates_with_recommendations_pass(self):
        r = _sample_report()
        r.成长资源包 = kbres.build_resource_candidates(_sample_match(), {})
        result = check_completeness(r)
        assert result["complete"], result["缺失项"]


# ---------- docx 导出新节 ----------


class TestExportDocx:
    def test_resource_pack_section_in_docx(self):
        report = _sample_report()
        report.成长资源包 = kbres.build_resource_candidates(_sample_match(), {})
        data = export_docx(report, created_at="2026-11-28 10:00:00")
        text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
        assert "六、成长资源包" in text
        assert "引用来源" not in text
        assert "后端开发方向能力要求与成长路径" in text
        assert "推荐理由" in text

    def test_empty_pack_placeholder(self):
        report = _sample_report()
        report.成长资源包 = GrowthResourcePack()
        data = export_docx(report, created_at="2026-11-28 10:00:00")
        text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
        assert "六、成长资源包" in text
        assert "暂无推荐资源" in text


# ---------- 旧格式兼容 ----------


class TestOldReportCompat:
    def test_json_without_pack_field_validates(self):
        """旧 content_json（无成长资源包键）经 model_validate 不崩，默认空 pack。"""
        legacy = json.loads(_sample_report().model_dump_json())
        legacy.pop("成长资源包")
        report = CareerReport.model_validate(legacy)
        assert report.成长资源包.候选数 == 0
        assert check_completeness(report)["complete"]


class TestJobDirectionFallback:
    def test_no_skill_signals_falls_back_to_job_direction(self):
        match = _sample_match()
        match["技能匹配"] = {
            "required_skills": [], "matched_skills": [], "missing_skills": [], "长尾归一记录": [],
        }
        full_profile = {"实习经历": ["实习A"], "证书清单": ["CET-6"], "项目经历": ["项目A", "项目B"]}
        pack = kbres.build_resource_candidates(match, full_profile, job_name="软件测试")
        assert pack.候选数 > 0
        assert any(r.文档 == "05" for r in pack.推荐)
