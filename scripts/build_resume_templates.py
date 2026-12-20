# -*- coding: utf-8 -*-
"""生成内置简历 docx 模板（阶段 C）。

用途：一次性生成 server/app/resources/resume_templates/ 下的 3 套模板 docx，
模板文件纳入版本管理；简历优化 Skill 以模板为排版底座，用占位符标记章节位置。
运行：python scripts/build_resume_templates.py
"""

from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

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
    ("tech", "技术研发简洁版", "1F4E79",
     ["edu", "skills", "projects", "interns", "certs", "campus", "self_eval"]),
    ("campus", "校招通用分节版", "2E5D4B",
     ["edu", "campus", "interns", "projects", "skills", "certs", "self_eval"]),
    ("data", "数据算法项目量化版", "4B3F72",
     ["skills", "projects", "edu", "interns", "certs", "campus", "self_eval"]),
]


def _set_east_asia(style, font_name: str = "微软雅黑") -> None:
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:eastAsia"), font_name)


def build_template(template_id: str, name: str, accent_hex: str, order: list[str]) -> None:
    doc = Document()
    accent = RGBColor.from_string(accent_hex)
    for style_name in ("Normal", "Title", "Heading 1"):
        _set_east_asia(doc.styles[style_name])
    normal = doc.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.font.name = "微软雅黑"
    doc.styles["Title"].font.size = Pt(22)
    doc.styles["Title"].font.color.rgb = accent
    doc.styles["Title"].font.bold = True
    h1 = doc.styles["Heading 1"]
    h1.font.size = Pt(13)
    h1.font.color.rgb = accent
    h1.font.bold = True

    doc.add_paragraph("{{姓名}}", style="Title")
    doc.add_paragraph("{{联系方式}}")
    doc.add_paragraph("求职意向：{{求职意向}}")
    for key in order:
        title, marker = SECS[key]
        doc.add_heading(title, level=1)
        doc.add_paragraph(marker)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc.save(OUT_DIR / f"{template_id}.docx")
    print(f"built {template_id}.docx ({name})")


def main() -> None:
    for tpl in TEMPLATES:
        build_template(*tpl)


if __name__ == "__main__":
    main()
