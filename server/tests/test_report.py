# -*- coding: utf-8 -*-
"""Task 6 单测：匹配分析组装 / 完整性检查 / docx 导出 / 编辑合并。

不涉及 LLM 与网络；报告结构用最小样本构造。
"""

import io

from docx import Document

from server.app.models.report import CareerReport, DimensionNote
from server.app.services.docx_export import export_docx
from server.app.services.report import (
    _ground_action_basis,
    build_match_analysis,
    check_completeness,
    delete_report,
    skill_hit_summary,
)


def _sample_match() -> dict:
    """run_match 输出形状的最小样本。"""
    return {
        "student_id": 1,
        "job_code": "J1",
        "职位名称": "Java 后端开发",
        "总分": 62.5,
        "匹配等级": "匹配度中等",
        "weights_used": {"基础要求": 0.2, "职业技能": 0.4, "职业素养": 0.2, "发展潜力": 0.2},
        "dimensions": [
            {"维度": "基础要求", "得分": 85.0, "权重": 0.2, "加权得分": 17.0, "证据链": []},
            {"维度": "职业技能", "得分": 40.0, "权重": 0.4, "加权得分": 16.0,
             "证据链": {"summary": "", "items": []}},
            {"维度": "职业素养", "得分": 70.0, "权重": 0.2, "加权得分": 14.0, "证据链": []},
            {"维度": "发展潜力", "得分": 60.0, "权重": 0.2, "加权得分": 12.0, "证据链": []},
        ],
        "技能匹配": {
            "required_skills": ["Java", "MySQL", "Redis"],
            "matched_skills": ["Java"],
            "missing_skills": ["MySQL", "Redis"],
            "长尾归一记录": [
                {"term": "Dubbo", "method": "unresolved"},
                {"term": "SpringCloud", "method": "llm", "normalized": "微服务", "similarity": 0.70},
            ],
        },
        "岗位画像已校准": True,
    }


def _sample_report() -> CareerReport:
    ma = build_match_analysis(_sample_match())
    ma.维度解读 = [DimensionNote(维度=d, 解读=f"{d}解读文本，内容足够长。")
                 for d in ("基础要求", "职业技能", "职业素养", "发展潜力")]
    return CareerReport(
        标题="张三 × Java 后端开发 职业生涯发展报告",
        学生概况="该同学为软件工程本科应届生，掌握 Java 等后端基础技能，有一段实习经历，"
               "整体竞争力中等，目标是 Java 后端开发岗位。",
        匹配分析=ma,
        职业目标与路径={
            "目标岗位": "Java 后端开发",
            "发展路径": [{"边类型": "晋升", "目标岗位": "高级 Java 工程师", "说明": "经验 3 年以上"}],
            "路径说明": "先补齐数据库与缓存技能，再沿图谱晋升路径发展。",
        },
        行动计划=[
            {"阶段": "短期", "周期": "1-3个月", "行动项": [
                {"事项": "刷 SQL 题 100 道", "依据": "匹配短板：MySQL 缺失"},
                {"事项": "学习 Redis 缓存并落地到项目", "依据": "匹配短板：Redis 缺失"},
            ]},
            {"阶段": "中期", "周期": "3-6个月", "行动项": [
                {"事项": "参与一段后端实习", "依据": "岗位画像：实习能力要求"},
                {"事项": "整理项目复盘并完成模拟面试", "依据": "相似岗位案例"},
            ]},
        ],
        评估与调整={"评估周期": "每月", "指标": ["SQL 刷题 100 道", "Redis 项目落地", "完成模拟面试 2 次"]},
    )


# ---------- build_match_analysis（确定性组装） ----------


def test_analysis_strengths_and_gaps():
    ma = build_match_analysis(_sample_match())
    assert ma.总分 == 62.5
    # 优势：基础要求 85 分应进入优势；职业技能 40 分不应出现
    assert any("基础要求" in s for s in ma.优势)
    assert not any(s.startswith("职业技能") for s in ma.优势)
    # 短板：职业技能 40 分 + 缺失技能 + unresolved 长尾都应列出
    assert any(s.startswith("职业技能") for s in ma.短板)
    assert any("MySQL" in g for g in ma.短板)
    assert any("Dubbo" in g for g in ma.短板)


def test_analysis_skill_summary_and_longtail():
    ma = build_match_analysis(_sample_match())
    assert ma.技能匹配.命中技能 == ["Java"]
    assert ma.技能匹配.缺失技能 == ["MySQL", "Redis"]
    # 识别出的技能名称给出可读说明；未识别的技能说明未计入评分（不暴露内部方法名）
    assert any("微服务" in n and "AI 辅助识别" in n for n in ma.技能匹配.长尾归一)
    assert any("Dubbo" in n and "暂未匹配到标准技能" in n for n in ma.技能匹配.长尾归一)
    assert not any("未归一" in n or "诚实拒绝" in n or "unresolved" in n for n in ma.技能匹配.长尾归一)


def test_skill_hit_summary_uses_requirement_groups():
    skill = {
        "requirement_groups": [
            {"类型": "任一", "技能": ["Java", "Python", "Go"]},
            {"类型": "全部", "技能": ["MySQL"]},
        ],
        "matched_skills": ["Java"],
        "required_skills": ["Java", "Python", "Go", "MySQL"],
    }
    assert skill_hit_summary(skill) == "已掌握岗位要求技能 1/2 项（含任一满足组）"
    # 无分组数据时回退到扁平技能数
    assert skill_hit_summary({"required_skills": ["A", "B"], "matched_skills": ["A"]}) == "已掌握岗位要求技能 1/2 项"
    assert skill_hit_summary({"required_skills": []}) is None


def test_delete_report_cascades_versions():
    from server.app.core.db import get_conn
    from server.app.services.report import ensure_report_table, ensure_report_versions_table

    conn = get_conn()
    try:
        ensure_report_table(conn)
        ensure_report_versions_table(conn)
        cur = conn.execute(
            "INSERT INTO reports (student_id, job_code, title, content_json, completeness_json)"
            " VALUES (1, 'J1', 't', '{}', '{}')"
        )
        rid = cur.lastrowid
        conn.execute(
            "INSERT INTO report_versions (report_id, title, content_json, completeness_json, source)"
            " VALUES (?, 't', '{}', '{}', 'snapshot')",
            (rid,),
        )
        conn.commit()
    finally:
        conn.close()

    assert delete_report(rid) is True
    assert delete_report(rid) is False
    conn = get_conn()
    try:
        assert conn.execute("SELECT 1 FROM reports WHERE id = ?", (rid,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM report_versions WHERE report_id = ?", (rid,)).fetchone() is None
    finally:
        conn.close()


def test_analysis_no_empty_strengths_or_gaps():
    # 全维度低分且总分低：优势走兜底文案；全维度高分且无缺失：短板走兜底文案
    m = _sample_match()
    m["总分"] = 30.0
    m["匹配等级"] = "匹配度较低"
    for d in m["dimensions"]:
        d["得分"] = 30.0
    ma = build_match_analysis(m)
    assert ma.优势 == ["暂无明显优势项，建议先补齐基础技能再对标岗位"]

    for d in m["dimensions"]:
        d["得分"] = 90.0
    m["技能匹配"]["missing_skills"] = []
    m["技能匹配"]["长尾归一记录"] = []
    ma2 = build_match_analysis(m)
    assert ma2.短板 == ["暂无明显短板，保持现有积累并强化优势即可"]


# ---------- check_completeness（规则引擎） ----------


def test_completeness_full_report_passes():
    result = check_completeness(_sample_report())
    assert result["complete"], result["缺失项"]


def test_completeness_detects_missing_sections():
    r = _sample_report()
    r.行动计划 = []
    r.学生概况 = "太短"
    r.匹配分析.短板 = []
    result = check_completeness(r)
    assert not result["complete"]
    joined = "；".join(result["缺失项"])
    assert "行动计划" in joined
    assert "学生概况" in joined
    assert "短板" in joined


def test_completeness_detects_missing_dimension_notes():
    r = _sample_report()
    r.匹配分析.维度解读 = r.匹配分析.维度解读[:2]
    result = check_completeness(r)
    assert not result["complete"]
    assert any("维度解读缺少" in i for i in result["缺失项"])


# ---------- export_docx（python-docx 往返校验） ----------


def test_export_docx_roundtrip():
    data = export_docx(_sample_report(), created_at="2026-11-17 12:00:00")
    assert len(data) > 5000  # 空 docx 也有几 KB，带完整内容应更大
    doc = Document(io.BytesIO(data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "学生概况" in text
    assert "张三 × Java 后端开发" in text
    assert "行动" in text
    # 表格内容校验（维度得分表 + 路径表）
    all_table_text = "\n".join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    )
    assert "基础要求" in all_table_text
    assert "高级 Java 工程师" in all_table_text


def test_update_report_merges_partial_fields(monkeypatch, tmp_path):
    """手动编辑：部分字段合并校验（不碰真实库，用 monkeypatch 隔离 IO）。"""
    import json

    from server.app.services import report as svc

    original = json.loads(_sample_report().model_dump_json())
    stored = {"content_json": json.dumps(original, ensure_ascii=False)}

    class FakeConn:
        def executescript(self, sql):
            pass

        def execute(self, sql, params=()):
            if "UPDATE" in sql:
                stored["content_json"] = params[1]
            return self

        def fetchone(self):
            return stored

        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(svc, "get_conn", lambda: FakeConn())

    updated, completeness = svc.update_report(1, {"学生概况": "全新概况文本，长度超过三十个字符，" * 2})
    assert updated.学生概况.startswith("全新概况文本")
    assert updated.匹配分析.总分 == 62.5  # 未提交的章节保持不变
    assert completeness["complete"]
    # 落库内容确实被替换
    assert "全新概况文本" in stored["content_json"]


def test_ground_action_basis_replaces_fabricated_jd_claims():
    from server.app.models.report import PlanAction, PlanStage

    stages = [PlanStage(阶段="短期", 周期="1-3 个月", 行动项=[
        PlanAction(事项="学习前端框架", 依据="JD 提到编写高质量代码、进行单元测试、撰写技术文档、参与代码评审和团队技术讨论"),
        PlanAction(事项="补齐 Python 技能", 依据="匹配结果显示缺少 Python 技能"),
    ])]
    context = {
        "match_summary": {"缺失技能": ["Python"], "命中技能": ["Java"]},
        "portrait_summary": {"专业技能": ["编程语言：熟悉 Java"]},
    }
    replaced = _ground_action_basis(stages, context)
    assert len(replaced) == 1
    assert stages[0].行动项[0].依据 == "基于本次匹配结果与目标岗位画像"
    assert "Python" in stages[0].行动项[1].依据


def test_ground_action_basis_strips_generic_templates():
    from server.app.models.report import PlanAction, PlanStage

    stages = [PlanStage(阶段="短期", 周期="1-3 个月", 行动项=[
        PlanAction(
            事项="把项目升级为 Spring Boot + MySQL + Redis 组合",
            依据="已熟悉 Spring Boot、MySQL 与 Redis；后端标准组合为 Spring Boot 加 MySQL 加 Redis；相似岗位 JD 片段中明确提到编写高质量代码、进行单元测试。",
        ),
        PlanAction(
            事项="完成岗位画像职责",
            依据="岗位画像包含负责产品核心模块的代码编写和测试职责。",
        ),
        PlanAction(
            事项="补齐数据测试",
            依据="匹配结果显示缺少数据测试技能，岗位画像要求数据一致性校验。",
        ),
    ])]
    context = {
        "match_summary": {
            "缺失技能": ["数据测试"], "命中技能": ["Java", "MySQL", "Redis"], "维度得分": {"职业技能": 50.0},
        },
        "portrait_summary": {
            "专业技能": ["Java：熟悉", "MySQL：熟悉", "Redis：熟悉", "数据测试：负责数据一致性校验"],
        },
        "similar": [{"片段摘录": "编写高质量代码、进行单元测试"}],
    }
    _ground_action_basis(stages, context)
    first = stages[0].行动项[0].依据
    assert "标准组合" not in first and "相似岗位" not in first
    assert "Spring Boot" in first
    second = stages[0].行动项[1].依据
    assert "岗位画像包含" not in second
    assert second == "缺失技能「数据测试」；职业技能维度 50 分"
    assert "数据一致性校验" in stages[0].行动项[2].依据


def test_ground_action_basis_limits_length_and_clauses():
    from server.app.models.report import PlanAction, PlanStage

    long_basis = (
        "岗位画像原文『深度理解Prompt Engineering并有实际大模型应用开发经验且具备端到端Agent项目落地能力』；"
        "缺失技能含「大模型」与「RAG」；建议补充端到端 Agent 实践与在线部署能力"
    )
    stages = [PlanStage(阶段="短期", 周期="1-3 个月", 行动项=[
        PlanAction(事项="补齐大模型应用能力", 依据=long_basis),
    ])]
    context = {
        "match_summary": {"缺失技能": ["大模型", "RAG"], "命中技能": ["Prompt工程"], "维度得分": {"职业技能": 50.0}},
        "portrait_summary": {
            "专业技能": ["大模型：深度理解Prompt Engineering并有实际大模型应用开发经验且具备端到端Agent项目落地能力"]
        },
    }
    _ground_action_basis(stages, context)
    basis = stages[0].行动项[0].依据
    assert len(basis) <= 60
    assert basis.count("；") <= 1
    assert basis.endswith("…")
