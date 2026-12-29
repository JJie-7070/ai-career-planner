# -*- coding: utf-8 -*-
"""生成内置简历 docx 模板（阶段 C）。

用途：一次性生成 server/app/resources/resume_templates/ 下的 3 套模板 docx，
模板文件纳入版本管理；简历优化 Skill 以模板为排版底座，用占位符标记章节位置。
运行：python scripts/build_resume_templates.py
"""

from pathlib import Path

from docx import Document
from docx.enum.text import WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "server" / "app" / "resources" / "resume_templates"

SECS = {
    "edu": ("教育背景", "{{EDU}}"),
    "skills": ("专业技能", "{{SKILLS}}"),
    "projects": ("项目经历", "{{PROJECTS}}"),
    "interns": ("实习经历", "{{INTERNS}}"),
    "certs": ("证书与荣誉", "{{CERTS}}"),
    "campus": ("校园经历", "{{CAMPUS}}"),
    "self_eval": ("自我评价", "{{SELF_EVAL}}"),
    "other": ("其他信息", "{{OTHER}}"),
}

TEMPLATES = [
    ("tech", "技术研发简洁版", "2F5B8F",
     ["edu", "skills", "projects", "interns", "certs", "campus", "self_eval"]),
    ("campus", "校招通用分节版", "2E5D4B",
     ["edu", "campus", "interns", "projects", "skills", "certs", "self_eval"]),
    ("data", "数据算法项目量化版", "4B3F72",
     ["skills", "projects", "edu", "interns", "certs", "campus", "self_eval"]),
]

FONT_NAME = "微软雅黑"
THEME_FONT_ATTRS = ("w:asciiTheme", "w:eastAsiaTheme", "w:hAnsiTheme", "w:cstheme")
P_BDR_SUCCESSORS = (
    "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
    "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN",
    "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
    "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc",
    "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl",
    "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange",
)


def _force_fonts(rfonts) -> None:
    """去掉主题字体属性并显式写死四个字体位，避免 Word/LibreOffice 按主题回退到等线/MS-Gothic。"""
    for attr in THEME_FONT_ATTRS:
        key = qn(attr)
        if key in rfonts.attrib:
            del rfonts.attrib[key]
    for attr in ("w:ascii", "w:eastAsia", "w:hAnsi", "w:cs"):
        rfonts.set(qn(attr), FONT_NAME)


def _set_style_fonts(style) -> None:
    rpr = style.element.get_or_add_rPr()
    _force_fonts(rpr.get_or_add_rFonts())


def _fix_doc_defaults(doc: Document) -> None:
    """文档默认字体同样去掉主题字体，兜底未显式设置样式的 run。"""
    styles_el = doc.styles.element
    rpr_default = styles_el.find(qn("w:docDefaults") + "/" + qn("w:rPrDefault"))
    if rpr_default is None:
        return
    rpr = rpr_default.find(qn("w:rPr"))
    if rpr is None:
        return
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    _force_fonts(rfonts)


def _remove_pbdr(style) -> None:
    ppr = style.element.find(qn("w:pPr"))
    if ppr is None:
        return
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is not None:
        ppr.remove(pbdr)


def _add_heading_rule(style, accent_hex: str) -> None:
    """章节标题下方加一条主题色细分隔线（复刻原简历版式）。"""
    ppr = style.element.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = OxmlElement("w:pBdr")
        ppr.insert_element_before(pbdr, *P_BDR_SUCCESSORS)
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "5")
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), accent_hex)
    pbdr.append(bottom)


def _add_meta_run(paragraph, text: str, size: float, color: RGBColor) -> None:
    run = paragraph.add_run(text)
    run.font.size = Pt(size)
    run.font.color.rgb = color
    rpr = run._r.get_or_add_rPr()
    _force_fonts(rpr.get_or_add_rFonts())


def build_template(template_id: str, name: str, accent_hex: str, order: list[str]) -> None:
    doc = Document()
    _fix_doc_defaults(doc)
    accent = RGBColor.from_string(accent_hex)
    dark = RGBColor.from_string("2B2B2B")
    muted = RGBColor.from_string("555555")
    meta_color = RGBColor.from_string("444444")
    # A4 紧凑单页版式：参照原简历版式，左右 1.5cm / 上下 1.1cm，正文 9.4pt 行距 1.0
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Cm(1.1)
    section.bottom_margin = Cm(1.0)
    section.left_margin = Cm(1.5)
    section.right_margin = Cm(1.5)
    for style_name in ("Normal", "Title", "Heading 1"):
        _set_style_fonts(doc.styles[style_name])

    normal = doc.styles["Normal"]
    normal.font.size = Pt(9.4)
    normal.font.name = FONT_NAME
    normal.font.color.rgb = dark
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.line_spacing = 1.0
    normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE

    title = doc.styles["Title"]
    _remove_pbdr(title)
    title.font.size = Pt(19.5)
    title.font.color.rgb = dark
    title.font.bold = True
    title.paragraph_format.space_before = Pt(0)
    title.paragraph_format.space_after = Pt(1)
    title.paragraph_format.line_spacing = 1.0

    h1 = doc.styles["Heading 1"]
    _add_heading_rule(h1, accent_hex)
    h1.font.size = Pt(10.9)
    h1.font.color.rgb = accent
    h1.font.bold = True
    h1.paragraph_format.space_before = Pt(7)
    h1.paragraph_format.space_after = Pt(2)
    h1.paragraph_format.line_spacing = 1.0
    h1.paragraph_format.keep_with_next = True

    doc.add_paragraph("{{姓名}}", style="Title")
    target = doc.add_paragraph()
    target.paragraph_format.space_after = Pt(1)
    _add_meta_run(target, "求职意向：{{求职意向}}", 9.5, muted)
    contact = doc.add_paragraph()
    _add_meta_run(contact, "{{联系方式}}", 8.8, meta_color)
    for key in order:
        title_text, marker = SECS[key]
        doc.add_heading(title_text, level=1)
        doc.add_paragraph(marker)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc.save(OUT_DIR / f"{template_id}.docx")
    print(f"built {template_id}.docx ({name})")


def main() -> None:
    for tpl in TEMPLATES:
        build_template(*tpl)


if __name__ == "__main__":
    main()
