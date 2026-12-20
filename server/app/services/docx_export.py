# -*- coding: utf-8 -*-
"""报告 Word 导出（SubTask 6.3）：python-docx 渲染 CareerReport → docx bytes。

章节顺序：标题 → 生成信息 → 学生概况 → 匹配分析（得分表/优势/短板/维度解读/技能匹配）
→ 职业目标与路径（路径表）→ 行动计划 → 评估与调整 → 成长资源包（一期A）。
"""

import io

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from server.app.models.report import CareerReport

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _use_cn_font(doc: Document, style_names: tuple[str, ...]) -> None:
    """标题/正文样式补中文字体（python-docx 默认不含 eastAsia 设置）。"""
    for name in style_names:
        style = doc.styles[name]
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), "微软雅黑")


def _bullets(doc: Document, items: list[str]) -> None:
    for item in items:
        doc.add_paragraph(item, style="List Bullet")


def _table(doc: Document, header: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Table Grid"
    for i, text in enumerate(header):
        table.rows[0].cells[i].text = text
    for row in rows:
        cells = table.add_row().cells
        for i, text in enumerate(row):
            cells[i].text = text


def export_docx(report: CareerReport, created_at: str = "", company_fullname: str = "") -> bytes:
    doc = Document()
    _use_cn_font(doc, ("Title", "Heading 1", "Heading 2", "Heading 3", "Normal"))
    doc.styles["Normal"].font.size = Pt(11)

    doc.add_heading(report.标题, level=0)
    meta = doc.add_paragraph()
    meta.add_run(
        f"匹配总分：{report.匹配分析.总分:.1f}　|　匹配等级：{report.匹配分析.匹配等级}　|　"
        f"目标岗位：{report.职业目标与路径.目标岗位}　|　"
        f"招聘公司：{company_fullname or '—'}　|　生成时间：{created_at}"
    )

    # 一、学生概况
    doc.add_heading("一、学生概况", level=1)
    doc.add_paragraph(report.学生概况)

    # 二、匹配分析
    ma = report.匹配分析
    doc.add_heading("二、匹配分析", level=1)
    _table(
        doc,
        ["维度", "得分", "权重", "加权得分"],
        [
            [dim, f"{score:.1f}", f"{ma.权重.get(dim, 0):.2f}", f"{ma.权重.get(dim, 0) * score:.1f}"]
            for dim, score in ma.维度得分.items()
        ],
    )
    doc.add_heading("优势", level=2)
    _bullets(doc, ma.优势)
    doc.add_heading("短板", level=2)
    _bullets(doc, ma.短板)
    doc.add_heading("维度解读", level=2)
    for note in ma.维度解读:
        doc.add_paragraph(f"{note.维度}：{note.解读}")
    doc.add_heading("技能匹配", level=2)
    doc.add_paragraph(f"命中技能：{'、'.join(ma.技能匹配.命中技能) or '无'}")
    doc.add_paragraph(f"缺失技能：{'、'.join(ma.技能匹配.缺失技能) or '无'}")
    for note in ma.技能匹配.长尾归一:
        doc.add_paragraph(f"技能名称识别：{note}")

    # 三、职业目标与路径
    goal = report.职业目标与路径
    doc.add_heading("三、职业目标与路径", level=1)
    doc.add_paragraph(f"目标岗位：{goal.目标岗位}")
    if goal.发展路径:
        _table(
            doc,
            ["边类型", "目标岗位", "说明"],
            [[p.边类型, p.目标岗位, p.说明] for p in goal.发展路径],
        )
    doc.add_paragraph(goal.路径说明)

    # 四、行动计划
    doc.add_heading("四、行动计划", level=1)
    for stage in report.行动计划:
        doc.add_heading(f"{stage.阶段}（{stage.周期}）" if stage.周期 else stage.阶段, level=2)
        _bullets(doc, [f"{a.事项}" + (f"（依据：{a.依据}）" if a.依据 else "") for a in stage.行动项])

    # 五、评估与调整
    doc.add_heading("五、评估与调整", level=1)
    if report.评估与调整.评估周期:
        doc.add_paragraph(f"评估周期：{report.评估与调整.评估周期}")
    _bullets(doc, report.评估与调整.指标)

    # 六、成长资源包（一期A：可执行内容优先于引用）
    doc.add_heading("六、成长资源包", level=1)
    pack = report.成长资源包
    if pack.推荐:
        for item in pack.推荐:
            anchor = f"（锚定：{'、'.join(item.锚定短板)}）" if item.锚定短板 else ""
            doc.add_paragraph(f"{item.文档名}（{item.方向}）{anchor}")
            doc.add_paragraph(f"推荐理由：{item.推荐理由}", style="List Bullet")
            if item.摘录:
                doc.add_paragraph(f"内容摘录：{item.摘录}", style="List Bullet")
    else:
        doc.add_paragraph("暂无推荐资源（知识库资料尚未嵌入）")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
