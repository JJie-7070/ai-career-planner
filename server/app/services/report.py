# -*- coding: utf-8 -*-
"""生涯报告服务（SubTask 6.1 / 6.2）。

生成流程（依赖 Task 5 匹配引擎与 Task 11 检索服务）：
1. run_match 获取匹配结果（词典确定性评分 + 长尾归一记录）
2. 岗位发展路径：graph_edges 中以目标岗位为起点的晋升/换岗边（确定性查询，晋升主线在前）
3. 参考资料：一次批量嵌入查询向量，检索知识库行业资料 + 相似岗位 JD 案例，
   仅作为 LLM 生成行动计划的上下文（不再作为报告章节展示）
4. LLM 生成叙述章节（学生概况/维度解读/路径说明/行动计划/评估指标），
   system 前缀固定；确定性章节（总分/优势短板/路径）代码组装
5. 规则引擎完整性检查 check_completeness

润色（6.2）：polish_report_section 支持学生概况/行动计划/维度解读三个章节，
保持事实与依据不变仅优化表达；手动编辑走 update_report 部分字段合并 + 重新校验。
"""

import json
import re

from server.app.core.db import (
    db_conn,
    ensure_rag_tables,
    ensure_report_table,
    ensure_report_versions_table,
    get_conn,
)
from server.app.core.llm import chat_json
from server.app.models.report import (
    CareerGoal,
    CareerReport,
    MatchAnalysis,
    PathStep,
    PolishNotes,
    PolishPlan,
    PolishText,
    ReportDraft,
    SkillMatchSummary,
)
from server.app.rag.embedder import embed_texts
from server.app.rag.retriever import VectorIndex
from server.app.services.matching import DIM_ORDER, run_match

SNIPPET_MAX = 150  # 引用摘录截断长度

GENERATE_SYSTEM = (
    "你是大学生职业生涯规划顾问，为人岗匹配系统撰写生涯报告的叙述部分。要求：\n"
    "1. 只依据输入数据撰写，不编造学生经历、岗位要求或引用来源；参考资料为空时不引用。\n"
    "2. 行动计划必须具体可执行，每条附简短依据（直接写依据内容，不要加「引用资料/岗位画像/匹配短板/相似岗位案例/学生画像」等来源前缀）；"
    "依据不超过 60 字、最多两个分句，且必须包含具体锚点（命中/缺失技能名、维度得分、岗位画像原文短引、岗位发展路径或知识库摘录）；"
    "禁止写「标准组合」「相似岗位 JD 片段」「岗位画像包含……职责」「行业通常/一般/常见」等没有具体内容的模板话术；"
    "全部行动项围绕目标岗位的能力深化与晋升主线，换岗路径只在路径说明中作为可选方向提及；"
    "依据只能引用输入数据中出现的事实（命中/缺失技能、维度得分、岗位画像原文、岗位发展路径、知识库摘录），"
    "不得补写输入中不存在的 JD 要求；无对应数据时只陈述匹配摘要中的事实（如职业技能维度得分与缺失技能），不得空泛带过。\n"
    "3. 语言为简体中文，客观、有鼓励性、面向大学生可读。\n"
    "4. 只输出符合用户消息中 schema 的 JSON 对象，不要输出多余文本。"
)

POLISH_SYSTEM = (
    "你是文字编辑，只做润色：保持事实、数字、技能名与依据引用完全不变，仅优化表达。"
    "只输出符合用户消息中 schema 的 JSON 对象。"
)

# 维度得分 → 优势 / 短板话术（确定性组装）
_DIM_STRENGTH = {
    "基础要求": "学历与经验满足岗位基础门槛",
    "职业技能": "已掌握岗位要求的多数核心技能",
    "职业素养": "抗压、沟通、学习能力的岗位匹配度较高",
    "发展潜力": "项目、证书与实习经历体现出较好的成长潜力",
}
_DIM_GAP = {
    "基础要求": "学历或经验未完全达到岗位门槛",
    "职业技能": "岗位要求的核心技能存在缺口",
    "职业素养": "岗位关注的职业素养维度匹配度偏低",
    "发展潜力": "项目、证书或实习积累相对薄弱",
}


def _clip(text: str, limit: int = SNIPPET_MAX) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def get_graph_paths(job_name: str) -> list[PathStep]:
    """图谱路径（确定性）：以目标岗位为起点的晋升/换岗边，晋升（主线）在前。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT edge_type, to_job, note FROM graph_edges WHERE from_job = ? "
            "ORDER BY CASE edge_type WHEN '晋升' THEN 0 ELSE 1 END, to_job",
            (job_name,),
        ).fetchall()
    finally:
        conn.close()
    return [PathStep(边类型=r["edge_type"], 目标岗位=r["to_job"], 说明=r["note"] or "") for r in rows]


def skill_hit_summary(skill: dict) -> str | None:
    """技能命中摘要：优先按“要求组”统计（任一满足组只算 1 项），避免 1/7 误导。"""
    groups = skill.get("requirement_groups") or []
    if groups:
        matched = set(skill.get("matched_skills") or [])
        hit = sum(1 for g in groups if any(name in matched for name in (g.get("技能") or [])))
        suffix = "（含任一满足组）" if any(g.get("类型") == "任一" for g in groups) else ""
        return f"已掌握岗位要求技能 {hit}/{len(groups)} 项{suffix}"
    required = skill.get("required_skills") or []
    if not required:
        return None
    return f"已掌握岗位要求技能 {len(skill.get('matched_skills') or [])}/{len(required)} 项"


def build_match_analysis(match: dict) -> MatchAnalysis:
    """从 run_match 结果确定性组装匹配分析章节（优势/短板规则化，可单测）。"""
    dims = {d["维度"]: d["得分"] for d in match["dimensions"]}
    skill = match["技能匹配"]

    def _fmt_score(v: float) -> str:
        return f"{float(v):.1f}".rstrip("0").rstrip(".")

    strengths: list[str] = []
    if match["总分"] >= 55:
        strengths.append(f"综合匹配得分 {_fmt_score(match['总分'])} 分（{match['匹配等级']}）")
    for dim in DIM_ORDER:
        score = dims.get(dim, 0.0)
        if score >= 70:
            desc = _DIM_STRENGTH[dim]
            if dim == "职业技能":
                desc = skill_hit_summary(skill) or desc
            strengths.append(f"{dim}（{score:.0f} 分）：{desc}")

    gaps: list[str] = []
    for dim in DIM_ORDER:
        score = dims.get(dim, 0.0)
        if score < 55:
            gaps.append(f"{dim}（{score:.0f} 分）：{_DIM_GAP[dim]}")
    if skill["missing_skills"]:
        missing = "、".join(skill["missing_skills"][:8])
        suffix = f" 等 {len(skill['missing_skills'])} 项" if len(skill["missing_skills"]) > 8 else ""
        gaps.append(f"缺少岗位要求的技能：{missing}{suffix}")
    unresolved = [r for r in skill["长尾归一记录"] if r.get("method") == "unresolved"]
    if unresolved:
        terms = "、".join(r["term"] for r in unresolved[:3])
        gaps.append(f"技能「{terms}」暂未匹配到标准技能，未计入技能评分")

    if not strengths:
        strengths.append("暂无明显优势项，建议先补齐基础技能再对标岗位")
    if not gaps:
        gaps.append("暂无明显短板，保持现有积累并强化优势即可")

    longtail_notes: list[str] = []
    method_labels = {"rag_high": "语义近似", "llm": "AI 辅助识别"}
    for r in skill["长尾归一记录"]:
        if r.get("method") in ("rag_high", "llm") and r.get("normalized"):
            way = method_labels.get(r["method"], "辅助识别")
            longtail_notes.append(f"「{r['term']}」识别为「{r['normalized']}」（{way}）")
        elif r.get("method") == "unresolved":
            longtail_notes.append(f"「{r['term']}」暂未匹配到标准技能，未计入评分")
        else:
            note = str(r.get("说明", "识别失败")).replace("长尾归一", "技能名称识别")
            longtail_notes.append(f"「{r.get('term')}」：{note}")

    return MatchAnalysis(
        总分=match["总分"],
        匹配等级=match["匹配等级"],
        权重=match["weights_used"],
        维度得分={dim: dims.get(dim, 0.0) for dim in DIM_ORDER},
        优势=strengths,
        短板=gaps,
        维度解读=[],  # LLM 填充
        技能匹配=SkillMatchSummary(
            命中技能=skill["matched_skills"],
            缺失技能=skill["missing_skills"],
            长尾归一=longtail_notes,
        ),
        岗位画像已校准=match["岗位画像已校准"],
    )


def _collect_refs(job_name: str, industry: str, job_code: str) -> list:
    """参考资料检索（仅作为 LLM 生成行动计划的上下文，不再作为报告章节展示）。"""
    conn = get_conn()
    try:
        ensure_rag_tables(conn)
        kb_count = conn.execute("SELECT COUNT(*) FROM kb_chunks WHERE embedding IS NOT NULL").fetchone()[0]
    finally:
        conn.close()

    queries = [job_name]  # 相似岗位查询
    if kb_count > 0:
        queries.append(f"{job_name} {industry} 职业发展 能力要求")  # 知识库查询
    vectors, _ = embed_texts(queries)
    index = VectorIndex.instance()

    refs = []
    similar = index.search_jd(job_name, top_k=4, query_vector=vectors[0])
    for hit in [h for h in similar if h["job_code"] != job_code][:2]:
        refs.append({"类型": "相似岗位", "来源": f"{hit['职位名称']}（JD 片段）", "摘录": _clip(hit["片段原文"]), "相似度": hit["相似度"]})
    if kb_count > 0:
        for hit in index.search_kb(queries[1], top_k=3, query_vector=vectors[1]):
            refs.append({"类型": "知识库", "来源": hit["source_file"], "摘录": _clip(hit["片段原文"]), "相似度": hit["相似度"]})
    return refs


def _norm_evidence_text(text: str) -> str:
    return re.sub(r"[\s，。；;：:、,.!！?？（）()【】\[\]「」“”\"'—\-]+", "", text or "").lower()


_GENERIC_BASIS_RE = re.compile(
    r"(标准组合|相似岗位(?:\s*JD)?\s*片段|相似岗位案例|岗位画像包含|行业(?:通常|一般|常见)|通常做法|一般做法|常见方案)"
)


def _strip_generic_clauses(basis: str) -> str:
    """去掉包含泛化模板话术的分句，保留其余有具体内容的依据。"""
    parts = re.split(r"[；;]", basis or "")
    kept = [p.strip() for p in parts if p.strip() and not _GENERIC_BASIS_RE.search(p)]
    return "；".join(kept)


def _fallback_concrete_basis(action, context: dict) -> str:
    """依据被清空时，用匹配摘要中的缺失/命中技能与维度得分生成确定性事实依据。"""
    ms = context.get("match_summary") or {}
    dims = ms.get("维度得分") or {}
    missing = [str(s) for s in (ms.get("缺失技能") or []) if s]
    matched = [str(s) for s in (ms.get("命中技能") or []) if s]
    text = f"{getattr(action, '事项', '')} {getattr(action, '依据', '')}"
    skill_score = float(dims.get("职业技能", 0) or 0)
    for skill in missing:
        if skill in text:
            return f"缺失技能「{skill}」；职业技能维度 {skill_score:.0f} 分"
    for skill in matched:
        if skill in text:
            return f"已掌握「{skill}」；可在此基础上深化"
    for dim in DIM_ORDER:
        if dim in text and dim in dims:
            return f"{dim}维度得分 {float(dims[dim]):.0f} 分"
    if missing:
        return f"缺失技能「{'、'.join(missing[:3])}」；职业技能维度 {skill_score:.0f} 分"
    return f"当前职业技能维度 {skill_score:.0f} 分"


BASIS_MAX_LEN = 60


def _clip_action_basis(text: str, limit: int = BASIS_MAX_LEN) -> str:
    """依据硬约束：最多两个分句、不超过 limit 字；超长优先在分句边界截断并加省略号。"""
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return ""
    clauses = [c.strip() for c in re.split(r"[；;]", clean) if c.strip()]
    if len(clauses) > 2:
        clean = "；".join(clauses[:2])
    if len(clean) <= limit:
        return clean
    head = clean[: limit - 1]
    cut = max(head.rfind(sep) for sep in ("；", ";", "，", ",", "、", "。", "：", ":"))
    if cut >= 20:
        head = head[:cut].rstrip("；;，,、。：: ")
    else:
        head = head.rstrip()
    return (head + "…")[:limit]


def _ground_action_basis(stages, context: dict) -> list[str]:
    """检查行动计划“依据”是否可在输入数据中找到支撑；收敛泛化模板话术并约束长度。"""
    corpus = _norm_evidence_text(json.dumps(context, ensure_ascii=False))
    replaced: list[str] = []
    for stage in stages:
        for action in stage.行动项:
            basis = (action.依据 or "").strip()
            if not basis:
                continue
            raw = re.sub(
                r"^(?:岗位画像|匹配短板|匹配结果|学生画像|相似岗位案例|引用资料|岗位要求|匹配分析)[：:]\s*",
                "",
                basis,
            )
            norm = _norm_evidence_text(raw)
            if len(norm) < 4:
                action.依据 = _clip_action_basis(basis)
                continue
            bigrams = {norm[i:i + 2] for i in range(len(norm) - 1)}
            if not bigrams:
                action.依据 = _clip_action_basis(basis)
                continue
            overlap = sum(1 for g in bigrams if g in corpus) / len(bigrams)
            if _GENERIC_BASIS_RE.search(basis):
                polished = _strip_generic_clauses(basis)
                if len(polished) > 80:
                    polished = polished[:80].rstrip("，；、 ") + "…"
                if polished:
                    norm_p = _norm_evidence_text(polished)
                    p_bigrams = {norm_p[i:i + 2] for i in range(len(norm_p) - 1)}
                    p_overlap = (
                        sum(1 for g in p_bigrams if g in corpus) / len(p_bigrams)
                        if p_bigrams else 0.0
                    )
                    if p_overlap < 0.25:
                        polished = ""
                replaced.append(f"{action.事项[:24]}：{basis[:40]}")
                action.依据 = polished or _fallback_concrete_basis(action, context)
            elif overlap < 0.25:
                replaced.append(f"{action.事项[:24]}：{basis[:40]}")
                action.依据 = "基于本次匹配结果与目标岗位画像"
            action.依据 = _clip_action_basis(action.依据)
    return replaced


def _llm_draft(context: dict) -> ReportDraft:
    """LLM 生成报告叙述章节（system 前缀固定，利于平台缓存）。"""
    schema = (
        '输出 JSON，schema：\n'
        '{"学生概况": str（60-150字，基于学生画像摘要概括，不编造）,\n'
        ' "维度解读": [{"维度": str, "解读": str}]（覆盖 基础要求/职业技能/职业素养/发展潜力 四方面，'
        '每条 1-2 句并引用具体证据，如命中/缺失技能、维度强度依据）,\n'
        ' "路径说明": str（结合岗位发展路径说明发展逻辑：晋升/深化路径是目标岗位的发展主线，'
        '换岗路径仅作为可选的横向发展方向简述，不得建议学生放弃目标岗位；发展路径为空则如实说明暂无公开发展路径数据，'
        '基于岗位画像给出一般性建议，不编造具体晋升年限）,\n'
        ' "行动计划": [{"阶段": "短期"|"中期", "周期": str, "行动项": [{"事项": str, "依据": str（不超过 60 字、最多两个分句；'
        '必须包含具体技能名/维度得分/原文短引等锚点；禁止「标准组合」「相似岗位 JD 片段」「岗位画像包含……职责」「行业通常/一般/常见」类模板话术）}]}]'
        '（短期 3-5 条、中期 2-4 条；事项具体到可执行，全部围绕目标岗位的能力深化与晋升主线，'
        '不得出现"试做/探索其他方向再决定是否转岗"类条目；依据直接写依据内容，'
        '只能引用输入数据里已有的事实，不得编造 JD 原文或要求；'
        '不要加「引用资料/岗位画像/匹配短板/相似岗位案例/学生画像」等来源前缀）,\n'
        ' "评估与调整": {"评估周期": str（写明"每 2 周做一次自评复盘，每 3 个月结合投递反馈校准"）,'
        ' "指标": [str, ...]}（3-5 条可量化指标）}'
    )
    prompt = (
        "## 输入数据\n"
        f"### 匹配结果摘要\n{json.dumps(context['match_summary'], ensure_ascii=False)}\n"
        f"### 学生画像摘要\n{json.dumps(context['student_summary'], ensure_ascii=False)}\n"
        f"### 岗位画像摘要\n{json.dumps(context['portrait_summary'], ensure_ascii=False)}\n"
        f"### 岗位发展路径（从当前岗位出发，可能为空）\n"
        f"{json.dumps(context['paths'], ensure_ascii=False)}\n"
        f"### 相似岗位案例（市场参照）\n{json.dumps(context['similar'], ensure_ascii=False)}\n"
        f"### 知识库资料摘录（可能为空）\n{json.dumps(context['kb_refs'], ensure_ascii=False)}\n\n"
        f"## 输出要求\n{schema}"
    )
    # 报告生成：思考模式（规划质量优先）+ 幂等缓存（同学生/同岗位重复生成零成本）
    draft, _ = chat_json(prompt, ReportDraft, system=GENERATE_SYSTEM, temperature=0.3, thinking=True, cache=True)
    return draft


def generate_report(
    student_id: int,
    job_code: str,
    weights: dict | None = None,
    progress=None,
    match_result_id: int | None = None,
) -> CareerReport:
    """生成完整报告：匹配 → 图谱 → 引用 → LLM 叙述 → 组装（不入库）。

    match_result_id 非空且属于同一学生/岗位时，直接复用该次匹配快照，避免重复计算与展示不一致；
    否则回退现场 run_match。
    progress：可选回调 (progress: int, stage: str) -> None，供异步任务上报真实阶段进度。
    """
    _report_progress = progress or (lambda p, s="": None)

    _report_progress(5, "读取人岗匹配结果")
    match = None
    if match_result_id:
        from server.app.services.match_store import get_match_result  # noqa: PLC0415

        record = get_match_result(int(match_result_id))
        if record and int(record["student_id"]) == int(student_id) and record["job_code"] == job_code:
            match = record["result"]
    if match is None:
        match = run_match(student_id, job_code, weights)

    _report_progress(15, "读取画像数据")
    conn = get_conn()
    try:
        student_row = conn.execute("SELECT name, profile_json FROM students WHERE id = ?", (student_id,)).fetchone()
        job_row = conn.execute("SELECT 职位名称, 所属行业 FROM jobs WHERE 职位编码 = ?", (job_code,)).fetchone()
        portrait_row = conn.execute(
            "SELECT portrait_json FROM job_portraits WHERE job_code = ?", (job_code,)
        ).fetchone()
    finally:
        conn.close()

    profile = json.loads(student_row["profile_json"]) if student_row else {}
    job_name = job_row["职位名称"] if job_row else match["职位名称"]
    industry = job_row["所属行业"] if job_row else ""
    portrait = json.loads(portrait_row["portrait_json"]) if portrait_row else {}

    _report_progress(25, "整理参考依据")
    analysis = build_match_analysis(match)
    paths = get_graph_paths(job_name)
    refs = _collect_refs(job_name, industry, job_code)

    dims = {d["维度"]: d["得分"] for d in match["dimensions"]}
    context = {
        "match_summary": {
            "总分": match["总分"],
            "匹配等级": match["匹配等级"],
            "维度得分": dims,
            "命中技能": match["技能匹配"]["matched_skills"],
            "缺失技能": match["技能匹配"]["missing_skills"],
            "长尾归一记录": match["技能匹配"]["长尾归一记录"],
        },
        "student_summary": {
            "姓名": student_row["name"] if student_row else "",
            "学历": profile.get("学历", ""),
            "专业": profile.get("专业", ""),
            "专业技能": (profile.get("专业技能", []) or [])[:8],
            "证书清单": profile.get("证书清单", []) or [],
            "项目数": len(profile.get("项目经历", []) or []),
            "实习数": len(profile.get("实习经历", []) or []),
            "维度强度": profile.get("维度强度", {}) or {},
            "竞争力评分": profile.get("竞争力评分"),
        },
        "portrait_summary": {
            "岗位名称": portrait.get("岗位名称", job_name),
            "专业技能": (portrait.get("专业技能", []) or [])[:8],
            "证书要求": portrait.get("证书要求", []) or [],
            "创新能力": _clip(portrait.get("创新能力", ""), 60),
            "学习能力": _clip(portrait.get("学习能力", ""), 60),
            "抗压能力": _clip(portrait.get("抗压能力", ""), 60),
            "沟通能力": _clip(portrait.get("沟通能力", ""), 60),
            "实习能力": _clip(portrait.get("实习能力", ""), 60),
        },
        "paths": [{"边类型": p.边类型, "目标岗位": p.目标岗位, "说明": p.说明} for p in paths],
        "similar": [
            {"职位名称": r["来源"], "片段摘录": r["摘录"], "相似度": r["相似度"]}
            for r in refs if r["类型"] == "相似岗位"
        ],
        "kb_refs": [
            {"来源": r["来源"], "摘录": r["摘录"]}
            for r in refs if r["类型"] == "知识库"
        ],
    }
    _report_progress(40, "生成报告内容（约 1-2 分钟）")
    draft = _llm_draft(context)
    _ground_action_basis(draft.行动计划, context)

    _report_progress(90, "整理报告章节")
    analysis.维度解读 = draft.维度解读
    student_name = (student_row["name"] if student_row else "") or f"学生{student_id}"
    return CareerReport(
        标题=f"{student_name} × {job_name} 职业生涯发展报告",
        学生概况=draft.学生概况,
        匹配分析=analysis,
        职业目标与路径=CareerGoal(目标岗位=job_name, 发展路径=paths, 路径说明=draft.路径说明),
        行动计划=draft.行动计划,
        评估与调整=draft.评估与调整,
    )


# ---------- 完整性检查（SubTask 6.2 规则引擎） ----------


def check_completeness(report: CareerReport) -> dict:
    """规则引擎：逐章节列缺失项，供前端提示与导出前把关。"""
    issues: list[str] = []
    if not report.标题.strip():
        issues.append("标题为空")
    if len(report.学生概况.strip()) < 30:
        issues.append("学生概况少于 30 字")
    if not report.匹配分析.优势:
        issues.append("匹配分析缺少优势项")
    if not report.匹配分析.短板:
        issues.append("匹配分析缺少短板项")
    covered = {n.维度 for n in report.匹配分析.维度解读}
    missing_dims = [d for d in DIM_ORDER if d not in covered]
    if missing_dims:
        issues.append(f"维度解读缺少：{'、'.join(missing_dims)}")
    if not report.职业目标与路径.目标岗位.strip():
        issues.append("职业目标为空")
    if not report.职业目标与路径.路径说明.strip():
        issues.append("缺少路径说明")
    stages = {s.阶段 for s in report.行动计划}
    if not {"短期", "中期"} <= stages:
        issues.append("行动计划缺少短期或中期阶段")
    for s in report.行动计划:
        if len(s.行动项) < 2:
            issues.append(f"{s.阶段}阶段行动项少于 2 条")
    if len(report.评估与调整.指标) < 3:
        issues.append("评估指标少于 3 条")
    return {"complete": not issues, "缺失项": issues}


# ---------- 润色（SubTask 6.2） ----------


def polish_report_section(report: CareerReport, section: str) -> CareerReport:
    """润色指定章节：学生概况（纯文本）/ 行动计划 / 维度解读（结构不变）。"""
    if section == "学生概况":
        prompt = (
            "请润色以下生涯报告章节，保持事实与依据不变，仅优化表达，80-200 字：\n\n"
            f"{report.学生概况}\n\n"
            '输出 JSON：{"润色文本": str}'
        )
        out, _ = chat_json(prompt, PolishText, system=POLISH_SYSTEM, cache=True)
        return report.model_copy(update={"学生概况": out.润色文本})
    if section == "行动计划":
        stages_json = json.dumps([s.model_dump() for s in report.行动计划], ensure_ascii=False)
        prompt = (
            "请润色以下行动计划 JSON，保持阶段划分、周期、行动项数量与每条依据的语义不变，"
            "仅优化事项的文字表达：\n\n"
            f"{stages_json}\n\n"
            '输出 JSON：{"行动计划": [{"阶段": str, "周期": str, "行动项": [{"事项": str, "依据": str}]}]}'
        )
        out, _ = chat_json(prompt, PolishPlan, system=POLISH_SYSTEM, cache=True)
        return report.model_copy(update={"行动计划": out.行动计划})
    if section == "维度解读":
        notes_json = json.dumps([n.model_dump() for n in report.匹配分析.维度解读], ensure_ascii=False)
        prompt = (
            "请润色以下维度解读 JSON，保持维度名与证据引用不变，仅优化解读文字：\n\n"
            f"{notes_json}\n\n"
            '输出 JSON：{"维度解读": [{"维度": str, "解读": str}]}'
        )
        out, _ = chat_json(prompt, PolishNotes, system=POLISH_SYSTEM, cache=True)
        merged = report.匹配分析.model_dump()
        merged["维度解读"] = [n.model_dump() for n in out.维度解读]
        return report.model_copy(update={"匹配分析": MatchAnalysis.model_validate(merged)})
    raise ValueError(f"不支持的润色章节：{section}（可选：学生概况 / 行动计划 / 维度解读）")


# ---------- 持久化（SubTask 6.2 手动编辑保存 / 6.3 导出取数） ----------


def save_report(
    student_id: int,
    job_code: str,
    report: CareerReport,
    completeness: dict,
    match_result_id: int = 0,
) -> int:
    conn = get_conn()
    try:
        ensure_report_table(conn)
        cur = conn.execute(
            "INSERT INTO reports"
            " (student_id, job_code, match_result_id, title, content_json, completeness_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                student_id,
                job_code,
                int(match_result_id or 0),
                report.标题,
                report.model_dump_json(),
                json.dumps(completeness, ensure_ascii=False),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _row_get(row, key: str, default=""):
    """兼容 sqlite3.Row 与测试替身 dict：缺列时返回默认值。"""
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def update_report(report_id: int, updates: dict, *, source: str = "manual_edit") -> tuple[CareerReport, dict]:
    """手动编辑：旧内容快照进 report_versions → 部分字段合并 → 校验 → 完整性检查 → 落库。"""
    conn = get_conn()
    try:
        ensure_report_table(conn)
        ensure_report_versions_table(conn)
        row = conn.execute(
            "SELECT title, content_json, completeness_json FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"报告不存在：{report_id}")
        old_content = _row_get(row, "content_json")
        merged = json.loads(old_content)
        merged.update({k: v for k, v in updates.items() if v is not None})
        updated = CareerReport.model_validate(merged)
        completeness = check_completeness(updated)
        # 版本快照（P2-3）：保存修改前的旧内容，失败不阻断主保存
        if updated.model_dump_json() != old_content:
            conn.execute(
                "INSERT INTO report_versions (report_id, title, content_json, completeness_json, source)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    report_id, _row_get(row, "title"), old_content,
                    _row_get(row, "completeness_json"), source,
                ),
            )
        conn.execute(
            "UPDATE reports SET title = ?, content_json = ?, completeness_json = ?, "
            "updated_at = datetime('now', 'localtime') WHERE id = ?",
            (updated.标题, updated.model_dump_json(), json.dumps(completeness, ensure_ascii=False), report_id),
        )
        conn.commit()
        return updated, completeness
    finally:
        conn.close()


VERSION_SOURCE_LABELS = {
    "manual_edit": "手动编辑前",
    "polish": "AI 润色前",
    "snapshot": "快照",
    "regenerate": "规范重生成前",
}


def list_report_versions(report_id: int) -> list[dict]:
    """报告历史版本列表（新→旧）；不返回完整正文，降低响应体积。"""
    with db_conn() as conn:
        ensure_report_table(conn)
        ensure_report_versions_table(conn)
        rows = conn.execute(
            "SELECT id, report_id, title, source, created_at FROM report_versions"
            " WHERE report_id = ? ORDER BY id DESC",
            (report_id,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "report_id": r["report_id"],
            "title": r["title"],
            "source": r["source"],
            "source_label": VERSION_SOURCE_LABELS.get(r["source"], r["source"] or "历史版本"),
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def get_report_version(report_id: int, version_id: int) -> dict | None:
    """单个历史版本完整内容（校验属于该报告）。"""
    with db_conn() as conn:
        ensure_report_versions_table(conn)
        row = conn.execute(
            "SELECT id, report_id, title, content_json, completeness_json, source, created_at"
            " FROM report_versions WHERE id = ? AND report_id = ?",
            (version_id, report_id),
        ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "report_id": row["report_id"],
        "title": row["title"],
        "source": row["source"],
        "source_label": VERSION_SOURCE_LABELS.get(row["source"], row["source"] or "历史版本"),
        "report": json.loads(row["content_json"]),
        "completeness": json.loads(row["completeness_json"] or "{}"),
        "created_at": row["created_at"],
        "is_current": False,
    }


def _section_size(value) -> int:
    if isinstance(value, str):
        return len(value)
    if value is None:
        return 0
    return len(json.dumps(value, ensure_ascii=False))


def compare_report_version(report_id: int, version_id: int) -> dict | None:
    """历史版本 vs 当前版本：按顶层章节对比是否有变化与篇幅差异。"""
    version = get_report_version(report_id, version_id)
    current = get_report(report_id)
    if version is None or current is None:
        return None
    left = version["report"]
    right = current["report"]
    changed: list[dict] = []
    unchanged: list[str] = []
    sections = list(dict.fromkeys(list(left.keys()) + list(right.keys())))
    for section in sections:
        lv, rv = left.get(section), right.get(section)
        if lv == rv:
            unchanged.append(section)
            continue
        changed.append(
            {
                "section": section,
                "left_chars": _section_size(lv),
                "right_chars": _section_size(rv),
                "char_delta": _section_size(rv) - _section_size(lv),
                "left": lv,
                "right": rv,
            }
        )
    return {
        "report_id": report_id,
        "base_version_id": version_id,
        "base_created_at": version["created_at"],
        "base_source_label": version["source_label"],
        "current_updated_at": current["updated_at"],
        "changed_sections": changed,
        "unchanged_sections": unchanged,
        "changed_count": len(changed),
    }


def get_report(report_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_report_table(conn)
        row = conn.execute(
            "SELECT r.id, r.student_id, r.job_code, r.match_result_id, r.title, r.content_json, "
            "r.completeness_json, r.created_at, r.updated_at, s.name AS student_name, "
            "j.职位名称, j.公司全称 FROM reports r "
            "LEFT JOIN students s ON r.student_id = s.id "
            "LEFT JOIN jobs j ON r.job_code = j.职位编码 WHERE r.id = ?",
            (report_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "id": row["id"],
        "student_id": row["student_id"],
        "student_name": row["student_name"],
        "job_code": row["job_code"],
        "match_result_id": int(row["match_result_id"] or 0),
        "职位名称": row["职位名称"],
        "公司全称": row["公司全称"],
        "title": row["title"],
        "report": json.loads(row["content_json"]),
        "completeness": json.loads(row["completeness_json"] or '{"complete": true, "缺失项": []}'),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def delete_report(report_id: int) -> bool:
    """删除报告及其历史版本快照；返回是否实际删除。"""
    with db_conn() as conn:
        ensure_report_table(conn)
        ensure_report_versions_table(conn)
        cur = conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
        if cur.rowcount == 0:
            return False
        conn.execute("DELETE FROM report_versions WHERE report_id = ?", (report_id,))
        conn.commit()
        return True


def list_reports(student_id: int | None = None, student_ids: list[int] | None = None) -> list[dict]:
    conn = get_conn()
    try:
        ensure_report_table(conn)
        where_parts: list[str] = []
        params = []
        if student_id is not None:
            where_parts.append("r.student_id = ?")
            params.append(student_id)
        if student_ids is not None:
            if not student_ids:
                return []
            where_parts.append("r.student_id IN (" + ",".join("?" * len(student_ids)) + ")")
            params.extend(int(s) for s in student_ids)
        where = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
        rows = conn.execute(
            "SELECT r.id, r.student_id, r.job_code, r.match_result_id, r.title, r.completeness_json, "
            "r.created_at, r.updated_at, s.name AS student_name, j.职位名称, j.公司全称 "
            f"FROM reports r LEFT JOIN students s ON r.student_id = s.id "
            f"LEFT JOIN jobs j ON r.job_code = j.职位编码 {where} ORDER BY r.id DESC",
            params,
        ).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        try:
            complete = json.loads(r["completeness_json"] or "{}").get("complete", True)
        except json.JSONDecodeError:
            complete = True
        items.append(
            {
                "id": r["id"],
                "student_id": r["student_id"],
                "student_name": r["student_name"],
                "job_code": r["job_code"],
                "match_result_id": int(r["match_result_id"] or 0),
                "职位名称": r["职位名称"],
                "公司全称": r["公司全称"],
                "title": r["title"],
                "complete": complete,
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        )
    return items
