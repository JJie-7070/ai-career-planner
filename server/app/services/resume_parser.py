# -*- coding: utf-8 -*-
"""简历解析服务（SubTask 4.1）：docx/pdf 双格式提取纯文本，异常文件明确报错。"""

import io
import re

from docx import Document
from pypdf import PdfReader

SUPPORTED_SUFFIXES = (".docx", ".pdf")
WS_RE = re.compile(r"[ \t\u3000]+")


class ResumeParseError(ValueError):
    """简历文件无法解析（格式不支持/损坏/无有效文本）。"""


def parse_resume(filename: str, data: bytes) -> str:
    """按文件后缀解析简历为纯文本。失败抛 ResumeParseError（消息可直接给前端）。"""
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix not in SUPPORTED_SUFFIXES:
        raise ResumeParseError(f"不支持的简历格式：{filename}（仅支持 .docx / .pdf）")
    try:
        text = _parse_docx(data) if suffix == ".docx" else _parse_pdf(data)
    except ResumeParseError:
        raise
    except Exception as exc:
        raise ResumeParseError(f"简历文件解析失败（可能已损坏或加密）：{type(exc).__name__}") from exc
    if len(WS_RE.sub("", text or "")) < 10:
        raise ResumeParseError("简历中未提取到有效文本内容（可能是扫描件/图片型 PDF）")
    return text


def _parse_docx(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    lines = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _parse_pdf(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return "\n".join(p for p in pages if p.strip())
