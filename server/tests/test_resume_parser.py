# -*- coding: utf-8 -*-
"""简历解析服务与完整度评分的单测（SubTask 4.1/4.2，全部确定性逻辑，不调 LLM）。"""

import io

import pytest
from docx import Document

from server.app.models.student import DIM_NAMES, StudentExtraction
from server.app.services.resume_parser import ResumeParseError, parse_resume
from server.app.services.students import compute_completeness


def _make_docx(paragraphs: list[str]) -> bytes:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestResumeParser:
    def test_docx_happy_path(self):
        data = _make_docx(["张明远", "本科 软件工程专业", "熟练掌握 Java 与 Spring Boot"])
        text = parse_resume("resume.docx", data)
        assert "张明远" in text and "Java" in text

    def test_docx_with_table(self):
        doc = Document()
        doc.add_paragraph("张明远")
        table = doc.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = "证书"
        table.rows[0].cells[1].text = "CET-4"
        buf = io.BytesIO()
        doc.save(buf)
        text = parse_resume("resume.docx", buf.getvalue())
        assert "CET-4" in text

    def test_unsupported_format(self):
        with pytest.raises(ResumeParseError, match="不支持的简历格式"):
            parse_resume("resume.txt", b"hello")

    def test_no_suffix(self):
        with pytest.raises(ResumeParseError, match="不支持的简历格式"):
            parse_resume("resume", b"hello")

    def test_corrupt_pdf(self):
        with pytest.raises(ResumeParseError, match="解析失败"):
            parse_resume("resume.pdf", b"%PDF-1.4 broken content")

    def test_empty_docx(self):
        data = _make_docx(["", "  "])
        with pytest.raises(ResumeParseError, match="未提取到有效文本"):
            parse_resume("resume.docx", data)


def _profile(**overrides) -> StudentExtraction:
    base = dict(
        姓名="张明远",
        学历="本科",
        专业="软件工程",
        专业技能=["Java：熟练"],
        证书清单=["CET-4"],
        项目经历=["校园平台：后端开发"],
        实习经历=["某科技公司：接口开发"],
        维度强度={dim: "中" for dim in DIM_NAMES},
        竞争力评分=70,
    )
    base.update(overrides)
    return StudentExtraction(**base)


class TestCompleteness:
    def test_full_profile(self):
        assert compute_completeness(_profile()) == 100.0

    def test_skills_only(self):
        p = _profile(证书清单=[], 项目经历=[], 实习经历=[], 维度强度={}, 姓名="", 学历="", 专业="")
        assert compute_completeness(p) == 25.0

    def test_partial_dims(self):
        p = _profile(维度强度={"创新能力": "强"})
        # 0.2+0.25+0.1+0.15+0.15 + 0.15*1/5 = 0.88
        assert compute_completeness(p) == 88.0

    def test_dim_not_mentioned_counts_zero(self):
        p = _profile(维度强度={dim: "简历未体现" for dim in DIM_NAMES})
        # 基本信息与四类内容齐全，五维全未体现
        assert compute_completeness(p) == 85.0

    def test_no_basic_info(self):
        p = _profile(姓名="", 学历="简历未体现", 专业="简历未体现")
        # 1.0 - 0.2 = 0.8
        assert compute_completeness(p) == 80.0
