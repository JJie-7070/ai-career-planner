# -*- coding: utf-8 -*-
"""面试准备包服务（扩展迭代三期 3.2，四件套之一）。

生成：匹配结果技能集（命中∪缺失，词表约束）+ KB 09 检索 → LLM 一次调用产出
题组草稿（题目带考察点/参考要点/追问链，为演练模式做数据底座）→ 候选外技能
分组剔除留痕（M10 选择式口径）+ 准备度确定性评分。词表信号为空时降级为
JD 原文口径：以岗位画像「专业技能」条目作菜单，类别由 AI 依据简历判断并留痕。

演练反馈（四件套之二）：确定性要点覆盖比对（词面相似度）+ LLM 补改进句，
反馈对照具体要点（证据链基因），不做语音/角色扮演 chat。
"""

import json
from difflib import SequenceMatcher

from pydantic import BaseModel

from server.app.core.db import ensure_rag_tables, get_conn
from server.app.core.llm import chat_json
from server.app.models.advice import (
    AnswerFeedback,
    InterviewGroup,
    InterviewPrepDraft,
)
from server.app.rag.embedder import embed_texts
from server.app.rag.retriever import VectorIndex
from server.app.services.match_store import get_latest_match
from server.app.services.matching import run_match

SNIPPET_MAX = 180
QUESTIONS_PER_SKILL = 3  # 每技能分组最多题数（控制单次生成体积）


def _load_context(student_id: int, job_code: str) -> dict:
    """学生画像 + 岗位 + 匹配结果（最新记录优先，无则实时匹配不落库）。"""
    conn = get_conn()
    try:
        student_row = conn.execute(
            "SELECT name, profile_json FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        job_row = conn.execute(
            "SELECT 职位名称, 职位描述 FROM jobs WHERE 职位编码 = ?", (job_code,)
        ).fetchone()
        portrait_row = conn.execute(
            "SELECT portrait_json FROM job_portraits WHERE job_code = ?", (job_code,)
        ).fetchone()
    finally:
        conn.close()
    if student_row is None:
        raise ValueError(f"学生画像不存在：{student_id}")
    if job_row is None:
        raise ValueError(f"岗位不存在：{job_code}")
    latest = get_latest_match(student_id, job_code)
    match = latest["result"] if latest else run_match(student_id, job_code)
    return {
        "student": student_row,
        "profile": json.loads(student_row["profile_json"]),
        "job": job_row,
        "portrait": json.loads(portrait_row["portrait_json"]) if portrait_row else {},
        "match": match,
        "latest": latest,
    }


def _collect_kb_context(skill_menu: list[str]) -> tuple[str, list[str]]:
    """KB 09（技术面试准备指南）检索：返回 (摘录拼接, 来源列表)。"""
    conn = get_conn()
    try:
        ensure_rag_tables(conn)
        kb_count = conn.execute(
            "SELECT COUNT(*) FROM kb_chunks WHERE embedding IS NOT NULL"
        ).fetchone()[0]
    finally:
        conn.close()
    if kb_count == 0:
        return "", []
    query = "技术面试 准备 " + " ".join(skill_menu[:6])
    vectors, _ = embed_texts([query])
    hits = VectorIndex.instance().search_kb(query, top_k=3, query_vector=vectors[0])
    snippets, sources, seen = [], [], set()
    for h in hits:
        source = h["source_file"].rsplit("/", 1)[-1]
        if source in seen:
            continue  # 同一文档多个分块命中时引用去重
        seen.add(source)
        snippets.append(f"《{source}》{h.get('片段原文', '')[:SNIPPET_MAX]}")
        sources.append(h["source_file"])
    return "\n".join(snippets), sources


def _jd_signal_menu(portrait: dict, max_items: int = 8) -> list[str]:
    """词表信号为空时的降级菜单：JD 原文画像「专业技能」条目名（冒号前缀）。

    画像条目形如「Web前端页面开发：负责公司项目web前端页面…」，取冒号前缀作分组名，
    避免长描述混入技能字段；仍保留选择式约束（技能字段逐字取自菜单）。
    """
    raw = portrait.get("专业技能") or portrait.get("专业技能要求") or []
    names: list[str] = []
    for item in raw:
        name = str(item).split("：", 1)[0].split(":", 1)[0].strip()
        if name and len(name) <= 20 and name not in names:
            names.append(name)
    return names[:max_items]


def generate_prep_draft(student_id: int, job_code: str, progress=None) -> dict:
    """LLM 生成面试题组草稿（思考模式关闭；技能分组受候选菜单约束）。"""
    _progress = progress or (lambda p, s="": None)
    ctx = _load_context(student_id, job_code)
    skill = ctx["match"]["技能匹配"]
    matched = list(skill.get("matched_skills") or [])
    missing = list(skill.get("missing_skills") or [])
    menu = list(dict.fromkeys(matched + missing))
    menu_source = "lexicon"  # 词表口径：命中∪缺失，类别由匹配结果校正
    if not menu:
        # 降级：词表未覆盖该 JD 时，用画像「专业技能」（兼容旧键「专业技能要求」）条目名
        # （JD 原文信号）直接作菜单，已掌握/缺失由 LLM 依据学生简历判断，口径留痕随结果返回供前端展示
        menu = _jd_signal_menu(ctx["portrait"])
        if not menu:
            raise ValueError("该岗位无词表技能信号，且画像未提取出专业技能要求，无法生成面试题组")
        menu_source = "jd_portrait"
        matched, missing = [], []

    _progress(20, "整理面试方法参考")
    kb_text, kb_sources = _collect_kb_context(menu)

    _progress(35, "生成面试问题")
    schema = (
        '输出 JSON，schema：\n'
        '{"自我介绍": str（150-250 字岗位定制版自我介绍，基于学生简历条目，不编造经历）,\n'
        ' "自我介绍精简": str（30 秒口语版，80 字以内）,\n'
        ' "分组": [{"技能": str（必须逐字取自技能菜单）,'
        ' "类别": "已掌握"|"缺失"（由菜单标注给出，不要改）,\n'
        ' "问题": [{"问题": str, "考察点": str, "参考要点": [str]（好答案的 3-5 个要点，可核对）,'
        ' "追问链": [str]（0-2 层追问）}],'
        ' "应对策略": str（缺失技能写诚实应对话术：如何承认不足并展示学习路径；'
        '已掌握技能写深入展示建议）}]}'
        '（每个技能分组 2-3 道题；"反问面试官"单列 2-3 条）,\n'
        ' "反问面试官": [str]'
    )
    if menu_source == "lexicon":
        menu_block = json.dumps({"已掌握": matched, "缺失": missing}, ensure_ascii=False)
        menu_rule = "技能分组只使用技能菜单内的技能名，不新增；类别以菜单标注为准，不要改；每题参考要点可核对、不空泛。"
    else:
        menu_block = (
            json.dumps(menu, ensure_ascii=False)
            + "（来源：JD 原文要求，词表未覆盖，无命中/缺失标注）"
        )
        menu_rule = (
            "技能分组只使用技能菜单内的技能名，不新增；每题参考要点可核对、不空泛；"
            "菜单无命中/缺失标注，类别由你依据学生简历条目判断（宁缺勿滥，简历无对应证据则标缺失）。"
        )
    prompt = (
        "## 输入数据\n"
        f"### 目标岗位\n{ctx['job']['职位名称']}\n"
        f"### 技能菜单（技能字段只能从中取值）\n{menu_block}\n"
        f"### 学生简历关键条目\n"
        f"{json.dumps({k: ctx['profile'].get(k, []) for k in ('专业技能', '项目经历', '实习经历', '证书清单', '自我评价')}, ensure_ascii=False)}\n"
        f"### 岗位画像摘要\n"
        f"{json.dumps({k: ctx['portrait'].get(k, '') for k in ('专业技能', '证书要求', '学习能力', '抗压能力')}, ensure_ascii=False)}\n"
        f"### 面试方法参考（KB 09）\n{kb_text or '（无）'}\n\n"
        f"## 输出要求\n{schema}"
    )
    system = (
        "你是技术面试辅导顾问，为大学生求职者生成面试准备包。要求：\n"
        f"1. {menu_rule}\n"
        "2. 缺失技能的应对策略必须诚实：不教学生编造经历，而是展示承认不足+学习路径+迁移能力。\n"
        "3. 语言为简体中文；只输出符合 schema 的 JSON 对象。"
    )
    draft, _ = chat_json(
        prompt, InterviewPrepDraft, system=system, temperature=0.2, thinking=False, cache=True
    )
    return {
        "draft": draft,
        "matched": matched,
        "missing": missing,
        "menu": menu,
        "menu_source": menu_source,
        "kb_sources": kb_sources,
        "职位名称": ctx["job"]["职位名称"],
        "match": ctx["match"],
        "latest": ctx["latest"],
    }


def filter_and_score_prep(draft_ctx: dict, student_id: int, job_code: str) -> dict:
    """候选外技能分组剔除留痕 + 类别校正 + 准备度确定性评分。

    两种口径：
    - lexicon（默认）：菜单 = 命中∪缺失，类别以匹配结果强制校正，准备度 = 命中/必需技能；
    - jd_portrait（降级）：菜单 = JD 原文画像技能要求，类别信任 LLM 依据简历的判断，
      准备度 = AI 标注的已掌握组占比，口径留痕随 prep 返回供前端展示。
    """
    draft: InterviewPrepDraft = draft_ctx["draft"]
    menu_source = draft_ctx.get("menu_source", "lexicon")
    menu = set(draft_ctx.get("menu") or (list(draft_ctx["matched"]) + list(draft_ctx["missing"])))
    matched_set = set(draft_ctx["matched"])
    kept: list[InterviewGroup] = []
    trace: list[str] = []
    for group in draft.分组:
        name = (group.技能 or "").strip()
        if name in menu:
            if menu_source == "lexicon":
                # 类别以匹配结果为准，防止 LLM 标错
                group.类别 = "已掌握" if name in matched_set else "缺失"
            elif group.类别 not in ("已掌握", "缺失"):
                group.类别 = "缺失"  # 降级口径下 LLM 类别值异常时收敛为缺失
            group.问题 = group.问题[:QUESTIONS_PER_SKILL]
            kept.append(group)
        else:
            trace.append(f"LLM 返回技能菜单外分组「{name}」已剔除")
    if menu_source == "jd_portrait":
        owned = sum(1 for g in kept if g.类别 == "已掌握")
        readiness = round(owned / len(kept) * 100, 1) if kept else 0.0
        menu_note = "该岗位要求未匹配到标准技能库，题组按 JD 原文生成，已掌握/缺失由 AI 依据简历判断"
    else:
        required = draft_ctx["match"]["技能匹配"].get("required_skills") or []
        readiness = round(len(draft_ctx["matched"]) / len(required) * 100, 1) if required else 0.0
        menu_note = ""
    prep = {
        "自我介绍": draft.自我介绍,
        "自我介绍精简": draft.自我介绍精简,
        "分组": [g.model_dump() for g in kept],
        "反问面试官": draft.反问面试官,
        "准备度": readiness,
        "菜单口径": menu_note,
        "过滤留痕": trace,
        "引用资料": draft_ctx["kb_sources"],
    }
    return {
        "prep": prep,
        "职位名称": draft_ctx["职位名称"],
        "match_summary": {
            "总分": draft_ctx["match"].get("总分"),
            "匹配等级": draft_ctx["match"].get("匹配等级"),
            "命中技能": draft_ctx["matched"],
            "缺失技能": draft_ctx["missing"],
            "match_result_id": draft_ctx["latest"]["id"] if draft_ctx["latest"] else None,
        },
    }


# ---------- 3.2b 逐题演练反馈 ----------

_COVER_RATIO = 0.45  # 要点与学生作答的词面相似度阈值（确定性覆盖判定）


def _is_covered(point: str, answer: str) -> bool:
    """确定性覆盖判定：要点整体或其核心子串与学生作答的词面相似度。"""
    if not point or not answer:
        return False
    ratio = SequenceMatcher(None, point, answer).ratio()
    if ratio >= _COVER_RATIO:
        return True
    # 长要点取核心片段（前 12 字）再比对，避免整句比对漏判
    core = point[:12].strip()
    if len(core) >= 4 and SequenceMatcher(None, core, answer).ratio() >= _COVER_RATIO:
        return True
    return False


class _LLMImproveOnly(BaseModel):
    """LLM 仅补改进句（覆盖/遗漏判定为确定性，不交给模型）。"""

    改进建议: str


def build_answer_feedback(question: str, points: list[str], answer: str) -> AnswerFeedback:
    """演练单题反馈：确定性要点覆盖比对 + LLM 一句改进建议（非思考模式）。"""
    covered = [p for p in points if _is_covered(p, answer)]
    missing = [p for p in points if p not in covered]
    if not points:
        covered, missing = [], []
    improve = ""
    try:
        prompt = (
            "面试演练：学生作答与标准要点比对后，请给一句具体改进建议（1-2 句，"
            "指向遗漏要点或表达结构，不编造学生没有的内容）。\n"
            f"题目：{question}\n"
            f"标准要点：{json.dumps(points, ensure_ascii=False)}\n"
            f"学生作答：{answer[:800]}\n"
            f"已覆盖：{json.dumps(covered, ensure_ascii=False)}\n"
            f"遗漏要点：{json.dumps(missing, ensure_ascii=False)}\n"
            '输出 JSON：{"改进建议": str}'
        )
        out, _ = chat_json(prompt, _LLMImproveOnly, system="你是面试教练，输出简体中文，只输出 JSON。", temperature=0.2)
        improve = out.改进建议
    except Exception:
        # LLM 失败时降级为规则文案，反馈结构不崩
        improve = (
            f"作答已覆盖 {len(covered)}/{len(points)} 个要点；"
            + (f"建议补充遗漏要点：{'、'.join(missing[:2])}。" if missing else "要点覆盖完整，注意表达的简洁与条理。")
        )
    return AnswerFeedback(覆盖要点=covered, 遗漏要点=missing, 改进建议=improve)


# ---------- 速览卡（四件套之三：临场一页纸，零 LLM 成本） ----------


def extract_cheatsheet(prep: dict, top_n: int = 5) -> dict:
    """确定性提炼临场速览：必考题 / 应对话术 / 反问 / 自我介绍精简版。"""
    must_ask = []
    for group in prep.get("分组") or []:
        for q in (group.get("问题") or [])[:2]:
            must_ask.append({
                "技能": group.get("技能", ""),
                "问题": q.get("问题", ""),
                "要点": (q.get("参考要点") or [])[:3],
            })
    must_ask = must_ask[:top_n]
    strategies = [
        f"{g['技能']}：{g['应对策略']}"
        for g in prep.get("分组") or []
        if g.get("类别") == "缺失" and g.get("应对策略")
    ]
    return {
        "自我介绍精简": prep.get("自我介绍精简", ""),
        "必考题": must_ask,
        "应对话术": strategies,
        "反问面试官": prep.get("反问面试官", []),
    }


def export_cheatsheet_docx(sheet: dict, job_name: str = "") -> bytes:
    """速览卡 → docx bytes（复用 docx_export 的中文字体与样式模式）。"""
    import io

    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt

    doc = Document()
    for name in ("Title", "Heading 1", "Heading 2", "Normal"):
        style = doc.styles[name]
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), "微软雅黑")
    doc.styles["Normal"].font.size = Pt(11)

    doc.add_heading("面试速览卡", level=0)
    if job_name:
        doc.add_paragraph(f"目标岗位：{job_name}")

    doc.add_heading("一、30 秒自我介绍", level=1)
    doc.add_paragraph(sheet.get("自我介绍精简") or "（未生成精简版）")

    doc.add_heading("二、必考题与答题要点", level=1)
    for i, q in enumerate(sheet.get("必考题") or [], 1):
        doc.add_paragraph(f"{i}. [{q.get('技能')}] {q.get('问题')}", style="List Bullet")
        for p in q.get("要点") or []:
            doc.add_paragraph(f"要点：{p}", style="List Bullet")

    doc.add_heading("三、缺失技能的诚实应对", level=1)
    for s in sheet.get("应对话术") or []:
        doc.add_paragraph(s, style="List Bullet")
    if not (sheet.get("应对话术") or []):
        doc.add_paragraph("无缺失技能话术，保持现有优势的展示即可。")

    doc.add_heading("四、反问面试官", level=1)
    for q in sheet.get("反问面试官") or []:
        doc.add_paragraph(q, style="List Bullet")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
