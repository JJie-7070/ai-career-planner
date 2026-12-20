# -*- coding: utf-8 -*-
"""模拟面试报告导出（P2）：session_payload → docx bytes。

章节：基本信息 → 综合评估（四维表）→ 优势/短板/薄弱技能/建议 → 评分标准
→ 逐题回顾（回答、单题反馈、参考答法与要点、语音过程参考指标）。
"""

import io
import re

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from server.app.services.docx_export import MEDIA_TYPE  # noqa: F401 统一媒体类型

_FILLER_RE = re.compile(r"(嗯|啊|额|呃|那个|就是说|然后呢)")


def _use_cn_font(doc: Document, style_names: tuple[str, ...]) -> None:
    for name in style_names:
        style = doc.styles[name]
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), "微软雅黑")


def _bullets(doc: Document, items: list[str], empty: str = "无") -> None:
    if not items:
        doc.add_paragraph(empty)
        return
    for item in items:
        doc.add_paragraph(str(item), style="List Bullet")


def _table(doc: Document, header: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Table Grid"
    for i, text in enumerate(header):
        table.rows[0].cells[i].text = text
    for row in rows:
        cells = table.add_row().cells
        for i, text in enumerate(row):
            cells[i].text = str(text or "")


def _speech_stats(turn: dict) -> str:
    """语音作答参考指标（不计入评分）：语速、口头禅次数。"""
    text = (turn.get("answer_text") or "").strip()
    duration = float(turn.get("duration_s") or 0)
    if turn.get("skipped") or duration < 3 or len(text) < 10:
        return ""
    chars = len(re.sub(r"\s+", "", text))
    rate = int(round(chars / duration * 60))
    fillers = len(_FILLER_RE.findall(text))
    return f"语音作答参考指标（不计入评分）：约 {rate} 字/分钟，口头禅/填充词约 {fillers} 次。"


def export_interview_docx(payload: dict) -> bytes:
    doc = Document()
    _use_cn_font(doc, ("Title", "Heading 1", "Heading 2", "Heading 3", "Normal"))
    doc.styles["Normal"].font.size = Pt(11)

    ev = payload.get("evaluation") or {}
    doc.add_heading("模拟面试报告", level=0)
    meta = doc.add_paragraph()
    job = payload.get("职位名称") or payload.get("job_code") or ""
    company = payload.get("公司全称") or "—"
    meta.add_run(
        f"目标岗位：{job}｜公司：{company}｜类型：{payload.get('mode_label', '')}｜"
        f"深度：{payload.get('difficulty_label', '')}｜综合得分：{ev.get('overall_score', '-')}｜"
        f"完成时间：{payload.get('ended_at') or payload.get('created_at', '')}"
    )

    doc.add_heading("一、综合评估", level=1)
    if ev.get("summary"):
        doc.add_paragraph(str(ev.get("summary")))
    dims = ev.get("dimensions") or []
    if dims:
        rows = []
        for d in dims:
            evidence = (
                f"Q{d.get('evidence_turn')}「{d.get('evidence_quote', '')}」"
                if d.get("evidence_valid")
                else "依据不足（该维度按 0 分处理）"
            )
            rows.append([
                d.get("dimension", ""),
                str(d.get("score", "")),
                d.get("comment", ""),
                evidence,
            ])
        _table(doc, ["维度", "得分", "评语", "回答原文依据"], rows)
    for w in ev.get("warnings") or []:
        doc.add_paragraph(f"提示：{w}")

    doc.add_heading("二、优势与短板", level=1)
    doc.add_heading("优势", level=2)
    _bullets(doc, ev.get("strengths") or [])
    doc.add_heading("短板", level=2)
    _bullets(doc, ev.get("weaknesses") or [])
    doc.add_heading("薄弱技能", level=2)
    weak = list(ev.get("weak_skills") or [])
    unmapped = list(ev.get("weak_skills_unmapped") or [])
    if weak:
        doc.add_paragraph("、".join(weak))
    else:
        doc.add_paragraph("未识别到需要补强的标准技能")
    if unmapped:
        doc.add_paragraph("词表外待归类：" + "、".join(unmapped))
    doc.add_heading("改进建议", level=2)
    _bullets(doc, ev.get("next_steps") or [])

    doc.add_heading("三、评分标准", level=1)
    if ev.get("overall_rule"):
        doc.add_paragraph(str(ev.get("overall_rule")))
    for item in ev.get("rubric") or payload.get("rubric") or []:
        doc.add_paragraph(
            f"{item.get('dimension', '')}（{item.get('desc', '')}）："
            + "；".join(f"{lv.get('range', '')} {lv.get('desc', '')}" for lv in (item.get("levels") or []))
        )

    doc.add_heading("四、逐题回顾", level=1)
    guidance = {int(g.get("seq", 0)): g for g in (ev.get("question_guidance") or []) if g.get("seq")}
    for t in payload.get("turns") or []:
        seq = int(t.get("seq", 0))
        tags = [str(t.get("question_type") or "面试题")]
        if t.get("is_followup"):
            tags.append("追问")
        if t.get("skipped"):
            tags.append("标记不会")
        doc.add_heading(f"第 {seq} 题（{' / '.join(tags)}）", level=2)
        doc.add_paragraph(f"题目：{t.get('question', '')}")
        if t.get("skipped"):
            doc.add_paragraph("我的回答：（标记不会，未作答）")
        else:
            doc.add_paragraph(f"我的回答：{t.get('answer_text', '')}")
        stats = _speech_stats(t)
        if stats:
            doc.add_paragraph(stats)
        fb = t.get("feedback") or {}
        if fb:
            doc.add_paragraph(f"即时反馈：{fb.get('comment', '')}")
            if fb.get("hits"):
                doc.add_paragraph("得分点：" + "；".join(fb.get("hits") or []))
            if fb.get("missed"):
                doc.add_paragraph("遗漏点：" + "；".join(fb.get("missed") or []))
            if fb.get("tip"):
                doc.add_paragraph(f"改进建议：{fb.get('tip')}")
        g = guidance.get(seq)
        if g:
            doc.add_paragraph(f"参考答法：{g.get('reference_answer', '')}")
            if g.get("key_points"):
                doc.add_paragraph("关键要点：" + "；".join(g.get("key_points") or []))
            if g.get("sources"):
                doc.add_paragraph("参考来源：" + "、".join(g.get("sources") or []))

    doc.add_paragraph()
    doc.add_paragraph("说明：本报告由模拟面试练习生成，评分仅作练习反馈，不作为真实录用依据；参考答法需结合自身真实经历调整，切勿照搬编造。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
