# -*- coding: utf-8 -*-
"""阶段 C：简历优化 Skill 测试（解析 / 事实校验 / 模板渲染 / 任务管线 / 归属校验）。"""

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml.ns import qn

from server.app.core.db import get_conn
from server.app.models.resume import ResumeRewriteItem, ResumeRewritePlan, ResumeSuggestion
from server.app.services import resume_optimizer, resume_pdf, resume_skill, resume_store
from server.app.services.resume_pdf import PdfConvertError
from server.app.services.resume_skill import (
    parse_resume_text,
    render_resume_docx,
    run_optimize_task,
    validate_rewrite_plan,
)
from server.app.services.resume_store import (
    abs_path,
    commit_resume_upload,
    get_resume_document,
    latest_upload,
    stage_resume_file,
)

RESUME_TEXT = """张三
电话 13800001111 ｜ 邮箱 zhangsan@example.com
求职意向：Java 后端开发工程师

教育背景
XX大学 软件工程 本科 2022-2026

专业技能
Java：熟练掌握
MySQL：熟悉
Spring Boot：熟悉

项目经历
- 校园二手交易平台：负责后端接口开发
- 使用 Spring Boot 实现订单模块，响应时间从 500ms 降至 200ms

实习经历
XX科技 后端实习生
- 参与接口联调与日志排查

证书与荣誉
大学英语六级
"""


@pytest.fixture()
def skill_env(monkeypatch, tmp_path):
    """把简历文件目录重定向到临时目录，避免测试写入项目 data/processed。"""
    resume_dir = tmp_path / "resumes"
    monkeypatch.setattr(resume_store, "ROOT", tmp_path)
    monkeypatch.setattr(resume_store, "RESUME_DIR", resume_dir)
    monkeypatch.setattr(resume_skill, "RESUME_DIR", resume_dir)
    return tmp_path


def _seed_student_and_job():
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('张三', 'resume', ?, 80.0, 65)",
            (json.dumps({"姓名": "张三", "专业技能": ["Java：熟练掌握"]}, ensure_ascii=False),),
        )
        student_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
            " VALUES ('Java工程师', '测试公司', 'CC_JAVA', '要求熟悉 Spring Boot 与 MySQL。')"
        )
        conn.execute(
            "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated)"
            " VALUES ('CC_JAVA', ?, 1)",
            (json.dumps({"专业技能": ["Java：熟悉", "Spring Boot：熟悉"]}, ensure_ascii=False),),
        )
        conn.commit()
        return student_id
    finally:
        conn.close()


class TestParse:
    def test_parse_basic_sections(self):
        content = parse_resume_text(RESUME_TEXT)
        assert content.name == "张三"
        assert "13800001111" in content.contact
        assert content.objective == "Java 后端开发工程师"
        assert content.education and "XX大学" in content.education[0].heading
        assert any("Java" in s for s in content.skills)
        assert len(content.projects) >= 1
        assert content.internships and "XX科技" in content.internships[0].heading
        assert any("英语六级" in c for c in content.certificates)
        assert "{{" not in content.model_dump_json()

    def test_empty_text_returns_empty_content(self):
        content = parse_resume_text("   ")
        assert content.name == "" and not content.skills

    def test_rewrite_prompt_guides_keyword_alignment(self):
        content = parse_resume_text(RESUME_TEXT)
        prompt = resume_skill.build_rewrite_prompt(
            content,
            RESUME_TEXT,
            {
                "job": {"职位名称": "Java工程师", "公司全称": "测试公司", "职位描述": "要求熟悉 Spring Boot"},
                "portrait": {"专业技能": ["Spring Boot：熟悉"]},
                "match": {"技能匹配": {"missing_skills": [], "matched_skills": ["Java"]}},
            },
        )
        assert "候选改写条目" in prompt
        assert "覆盖候选列表中所有与目标岗位直接相关的条目" in prompt
        assert "禁止只做同义词替换" in prompt


class TestFactValidation:
    def test_valid_rewrite_applied(self):
        content = parse_resume_text(RESUME_TEXT)
        bullet = content.projects[0].bullets[0]
        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="projects.0.bullets.0",
            rewritten="负责校园二手交易平台后端接口开发，支撑订单与商品模块",
            source_quotes=["负责后端接口开发"],
            reason="突出职责与模块",
        )])
        new_content, changes, rejected, suggestions = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert len(changes) == 1 and not rejected and not suggestions
        assert changes[0]["original"] == bullet
        assert new_content.projects[0].bullets[0].startswith("负责校园二手交易平台")

    def test_reject_fabricated_quote(self):
        content = parse_resume_text(RESUME_TEXT)
        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="projects.0.bullets.0",
            rewritten="负责校园二手交易平台后端接口开发",
            source_quotes=["负责高并发分布式系统架构设计"],
            reason="",
        )])
        new_content, changes, rejected, _ = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert not changes and len(rejected) == 1
        assert "原文" in rejected[0]["reason"]
        assert new_content.projects[0].bullets[0] == content.projects[0].bullets[0]

    def test_reject_new_number_and_new_skill(self):
        content = parse_resume_text(RESUME_TEXT)
        plan = ResumeRewritePlan(rewrites=[
            ResumeRewriteItem(
                item_id="projects.0.bullets.0",
                rewritten="负责后端接口开发，性能提升 300%",
                source_quotes=["负责后端接口开发"],
            ),
            ResumeRewriteItem(
                item_id="projects.0.bullets.0",
                rewritten="使用 Docker 负责后端接口开发",
                source_quotes=["负责后端接口开发"],
            ),
        ])
        _, changes, rejected, _ = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert not changes
        assert len(rejected) == 2
        reasons = "；".join(r["reason"] for r in rejected)
        assert "数字" in reasons and "技能" in reasons

    def test_reject_duplicate_and_missing_item(self):
        content = parse_resume_text(RESUME_TEXT)
        plan = ResumeRewritePlan(rewrites=[
            ResumeRewriteItem(item_id="projects.0.bullets.0", rewritten="负责后端接口开发", source_quotes=["负责后端接口开发"]),
            ResumeRewriteItem(item_id="projects.0.bullets.0", rewritten="负责后端接口开发", source_quotes=["负责后端接口开发"]),
            ResumeRewriteItem(item_id="not.exist.0", rewritten="x", source_quotes=["负责后端接口开发"]),
        ])
        _, changes, rejected, _ = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert len(changes) == 1
        assert len(rejected) == 2

    def test_objective_same_text_is_noop_and_change_becomes_suggestion(self):
        content = parse_resume_text(RESUME_TEXT)
        # 去掉重复标签后与原意向一致：视为无改动，不计 changes
        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="objective",
            rewritten="求职意向：Java 后端开发工程师",
            source_quotes=["求职意向：Java 后端开发工程师"],
        )])
        new_content, changes, rejected, suggestions = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert not rejected and not changes and not suggestions
        assert new_content.objective == "Java 后端开发工程师"
        # 真正改写职业意向：不自动应用，转入待确认建议
        plan2 = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="objective",
            rewritten="全栈开发工程师",
            source_quotes=["求职意向：Java 后端开发工程师"],
        )])
        content2, changes2, rejected2, suggestions2 = validate_rewrite_plan(plan2, RESUME_TEXT, content)
        assert not rejected2 and not changes2
        assert suggestions2 and suggestions2[0]["section"] == "求职意向"
        assert content2.objective == "Java 后端开发工程师"

    def test_suggestions_kept_separate_and_not_applied(self):
        content = parse_resume_text(RESUME_TEXT)
        plan = ResumeRewritePlan(
            rewrites=[],
            suggestions=[ResumeSuggestion(section="专业技能", text="建议补充 Docker", reason="岗位常见要求")],
        )
        new_content, changes, rejected, suggestions = validate_rewrite_plan(plan, RESUME_TEXT, content)
        assert suggestions and suggestions[0]["text"].startswith("建议补充")
        assert not changes and not rejected
        assert new_content.model_dump() == content.model_dump()


class TestRender:
    @pytest.mark.parametrize("template_id", ["tech", "campus", "data"])
    def test_render_all_templates(self, template_id):
        content = parse_resume_text(RESUME_TEXT)
        content.projects[0].bullets[0] = "改写后的项目要点"
        data = render_resume_docx(template_id, content)
        assert len(data) > 1000
        doc = Document(io.BytesIO(data))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        assert "张三" in full_text
        assert "改写后的项目要点" in full_text
        assert "{{" not in full_text
        assert "13800001111" in full_text

    def test_render_unknown_template_raises(self):
        content = parse_resume_text(RESUME_TEXT)
        with pytest.raises(resume_skill.ResumeSkillError, match="模板不存在"):
            render_resume_docx("nope", content)

    @pytest.mark.parametrize("template_id", ["tech", "campus", "data"])
    def test_templates_use_compact_a4_layout(self, template_id):
        content = parse_resume_text(RESUME_TEXT)
        doc = Document(io.BytesIO(render_resume_docx(template_id, content)))
        sec = doc.sections[0]
        assert abs(sec.page_width.mm - 210) < 1
        assert abs(sec.page_height.mm - 297) < 1
        normal = doc.styles["Normal"]
        assert normal.paragraph_format.line_spacing == 1.0
        assert normal.paragraph_format.space_after.pt == 0

    @pytest.mark.parametrize("template_id", ["tech", "campus", "data"])
    def test_templates_explicit_fonts_and_docx_validation(self, template_id):
        content = parse_resume_text(RESUME_TEXT)
        data = render_resume_docx(template_id, content)
        doc = Document(io.BytesIO(data))
        for name in ("Normal", "Title", "Heading 1"):
            rpr = doc.styles[name].element.find(qn("w:rPr"))
            rfonts = rpr.find(qn("w:rFonts")) if rpr is not None else None
            assert rfonts is not None
            for attr in ("w:asciiTheme", "w:eastAsiaTheme", "w:hAnsiTheme", "w:cstheme"):
                assert rfonts.get(qn(attr)) is None
            assert rfonts.get(qn("w:eastAsia")) == "微软雅黑"
        check = resume_skill.validate_rendered_docx(data, content)
        assert check["ok"] is True
        assert check["font_ok"] is True

    def test_contact_label_kept_on_new_line(self):
        text = (
            "张三\n"
            "女 · 2002.12 ｜ 某大学 · 本科 ｜ 13800001111 ｜ a@b.com ｜\n"
            "意向城市：广州 / 深圳\n"
            "教育背景\n某大学 计算机 本科\n"
        )
        content = parse_resume_text(text)
        assert content.contact.endswith("意向城市：广州 / 深圳")
        assert content.contact_lines and content.contact_lines[-1] == "意向城市：广州 / 深圳"
        doc = Document(io.BytesIO(render_resume_docx("tech", content)))
        para = next(p for p in doc.paragraphs if "意向城市" in p.text)
        assert "<w:br" in para._p.xml

    def test_render_empty_section_removes_heading(self):
        content = parse_resume_text("李四\n电话 13900002222\n\n教育背景\nXX大学 计算机 本科\n")
        data = render_resume_docx("tech", content)
        doc = Document(io.BytesIO(data))
        texts = [p.text for p in doc.paragraphs]
        assert "李四" in texts
        assert not any("{{" in t for t in texts)


class TestPipeline:
    def test_optimize_task_end_to_end(self, skill_env, monkeypatch):
        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"fake-docx-bytes")
        upload_id = commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        assert latest_upload(student_id)["id"] == upload_id

        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="projects.0.bullets.0",
            rewritten="负责校园二手交易平台后端接口开发",
            source_quotes=["负责后端接口开发"],
            reason="对齐岗位关键词",
        )])
        monkeypatch.setattr(resume_skill, "chat_json", lambda *a, **kw: (plan, {}))
        progress_calls = []
        result = run_optimize_task(
            student_id, "CC_JAVA", "tech", progress=lambda p, s="": progress_calls.append((p, s))
        )
        assert result["document_id"] >= 1
        assert result["changes"] == 1
        assert result["template_id"] == "tech"
        doc_row = get_resume_document(result["document_id"])
        assert doc_row["student_id"] == student_id
        assert len(doc_row["diff"]["changes"]) == 1
        diff = doc_row["diff"]
        assert diff["template_version"] == resume_skill.RESUME_TEMPLATE_VERSION
        assert set(diff["metrics"]) == {"before", "after"}
        assert "keyword_hit_rate" in diff["metrics"]["after"]
        assert "warnings" in diff["validation"]
        assert "reorder" in diff
        out_file = abs_path(doc_row["output_path"])
        assert out_file.exists()
        text = "\n".join(p.text for p in Document(str(out_file)).paragraphs)
        assert "负责校园二手交易平台后端接口开发" in text
        # 原始上传文件保留（不覆盖）
        assert abs_path(latest_upload(student_id)["file_path"]).exists()
        assert progress_calls

    def test_optimize_task_without_upload_fails(self, skill_env):
        student_id = _seed_student_and_job()
        with pytest.raises(resume_skill.ResumeSkillError, match="原始简历"):
            run_optimize_task(student_id, "CC_JAVA", "tech")


class TestApiOwnership:
    def test_document_detail_rejects_other_student(self, skill_env, monkeypatch):
        from fastapi.testclient import TestClient
        from server.app.main import app

        # 不触发真实 LLM：直接构造一条 resume_documents 记录
        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"x")
        upload_id = commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        out = skill_env / "resumes" / str(student_id) / "opt.docx"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"docx")
        doc_id = resume_store.save_resume_document(
            student_id, "CC_JAVA", "tech", upload_id, out, {"changes": [], "rejected": [], "suggestions": []}
        )
        client = TestClient(app)
        r = client.get(f"/api/resumes/documents/{doc_id}", params={"student_id": student_id})
        assert r.status_code == 200
        r_bad = client.get(f"/api/resumes/documents/{doc_id}", params={"student_id": student_id + 999})
        assert r_bad.status_code == 403
        r_over = client.get("/api/resumes/overview", params={"student_id": student_id})
        assert r_over.status_code == 200
        assert r_over.json()["latest_upload"]["id"] == upload_id

    def test_upload_resume_only_keeps_profile(self, skill_env):
        """求职准备页直接上传原始简历：只保存简历，不改动学生画像。"""
        import io

        from docx import Document
        from fastapi.testclient import TestClient
        from server.app.core.db import get_conn
        from server.app.main import app

        student_id = _seed_student_and_job()
        conn = get_conn()
        try:
            before = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student_id,)
            ).fetchone()["profile_json"]
        finally:
            conn.close()
        doc = Document()
        doc.add_paragraph("李华 本科 软件工程")
        doc.add_paragraph("熟练掌握 Java 与 MySQL，有校园项目与实习经历。")
        buf = io.BytesIO()
        doc.save(buf)
        client = TestClient(app)
        r = client.post(
            "/api/resumes/upload",
            params={"student_id": student_id},
            files={"file": ("resume.docx", buf.getvalue(),
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert r.status_code == 200
        assert r.json()["upload_id"] >= 1
        assert latest_upload(student_id) is not None
        conn = get_conn()
        try:
            after = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student_id,)
            ).fetchone()["profile_json"]
        finally:
            conn.close()
        assert after == before


WRAPPED_RESUME = """张三
求职意向：前端开发工程师（2026 届）
女 · 2003.02 ｜ 某大学 · 计算机科学与技术 · 本科 ｜ 13800001111 ｜ zhangsan@example.com ｜ 意向城市：深圳 /
广州
教育背景
某大学 · 计算机科学与技术专业 · 本科
 2022.09 — 2026.06
主修课程：数据结构、计算机网络、软件工程
GPA 3.6 / 4.0（专业前 20%）
专业技能
 ■ 前端基础：熟练掌握 HTML5、CSS3、JavaScript（ES6+）与
TypeScript，理解事件循环与浏览器渲染机制
■ 框架与工程化：熟悉 Vue3、Pinia、Element Plus，了解 React 与
Next.js
实习经历
深圳某科技公司 · 前端开发实习生
 2025.06 — 2025.09
■ 负责运营后台 3 个核心页面开发，封装 8 个可复用组件
■ 主导首屏性能优化，首屏 LCP 由 3.8s 降至 1.6s
个人项目
低代码可视化大屏编辑器（个人项目）
 2025.02 — 2025.05
技术栈：Vue3 · TypeScript · Pinia · ECharts
 ■ 实现拖拽布局与 JSON Schema 持久化
证书与荣誉
大学英语六级 CET-6（562 分）
"""


class TestPdfExport:
    @staticmethod
    def _write_fake_pdf(docx_path, pdf_path):
        Path(pdf_path).write_bytes(b"%PDF-1.4\nfake-pdf")
        return Path(pdf_path)

    def test_convert_docx_to_pdf_invokes_soffice_and_checks_magic(self, tmp_path, monkeypatch):
        docx_path = tmp_path / "demo.docx"
        docx_path.write_bytes(b"fake-docx")
        pdf_path = tmp_path / "demo.pdf"

        def fake_run(cmd, **kwargs):
            outdir = Path(cmd[cmd.index("--outdir") + 1])
            src = Path(cmd[-1])
            (outdir / f"{src.stem}.pdf").write_bytes(b"%PDF-1.4\nok")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(resume_pdf, "find_soffice", lambda: "soffice")
        monkeypatch.setattr(resume_pdf.subprocess, "run", fake_run)
        result = resume_pdf.convert_docx_to_pdf(docx_path, pdf_path)
        assert result == pdf_path
        assert pdf_path.read_bytes().startswith(b"%PDF-")

    def test_convert_raises_when_soffice_missing(self, tmp_path, monkeypatch):
        docx_path = tmp_path / "demo.docx"
        docx_path.write_bytes(b"fake-docx")
        monkeypatch.setattr(resume_pdf, "find_soffice", lambda: None)
        with pytest.raises(PdfConvertError, match="LibreOffice"):
            resume_pdf.convert_docx_to_pdf(docx_path, tmp_path / "demo.pdf")

    def test_optimize_task_generates_pdf(self, skill_env, monkeypatch):
        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"fake-docx-bytes")
        commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="projects.0.bullets.0",
            rewritten="负责校园二手交易平台后端接口开发",
            source_quotes=["负责后端接口开发"],
        )])
        monkeypatch.setattr(resume_skill, "chat_json", lambda *a, **kw: (plan, {}))
        monkeypatch.setattr(resume_skill, "convert_docx_to_pdf", self._write_fake_pdf)
        result = run_optimize_task(student_id, "CC_JAVA", "tech")
        assert result["pdf_status"] == "ready"
        assert result["pdf_available"] is True
        doc = get_resume_document(result["document_id"])
        assert doc["pdf_status"] == "ready"
        assert doc["pdf_available"] is True
        pdf_file = abs_path(doc["pdf_path"])
        assert pdf_file.exists() and pdf_file.read_bytes().startswith(b"%PDF-")

    def test_pdf_failure_keeps_docx_and_retry(self, skill_env, monkeypatch):
        from fastapi.testclient import TestClient
        from server.app.main import app

        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"fake-docx-bytes")
        commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        plan = ResumeRewritePlan(rewrites=[])
        monkeypatch.setattr(resume_skill, "chat_json", lambda *a, **kw: (plan, {}))

        def fail_convert(*a, **kw):
            raise PdfConvertError("当前环境未安装 LibreOffice")

        monkeypatch.setattr(resume_skill, "convert_docx_to_pdf", fail_convert)
        result = run_optimize_task(student_id, "CC_JAVA", "tech")
        assert result["pdf_status"] == "failed"
        assert result["pdf_available"] is False
        doc = get_resume_document(result["document_id"])
        assert doc["pdf_status"] == "failed"
        assert "LibreOffice" in doc["pdf_error"]
        assert abs_path(doc["output_path"]).exists()

        client = TestClient(app)
        r_missing = client.get(
            f"/api/resumes/documents/{doc['id']}/download",
            params={"student_id": student_id, "format": "pdf"},
        )
        assert r_missing.status_code == 404
        r_docx = client.get(
            f"/api/resumes/documents/{doc['id']}/download",
            params={"student_id": student_id},
        )
        assert r_docx.status_code == 200

        # 环境恢复后点击重试：生成 PDF 并回写状态
        monkeypatch.setattr(resume_skill, "convert_docx_to_pdf", self._write_fake_pdf)
        r_retry = client.post(
            f"/api/resumes/documents/{doc['id']}/pdf",
            params={"student_id": student_id},
        )
        assert r_retry.status_code == 200
        assert r_retry.json()["pdf_available"] is True
        r_pdf = client.get(
            f"/api/resumes/documents/{doc['id']}/download",
            params={"student_id": student_id, "format": "pdf"},
        )
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"].startswith("application/pdf")

    def test_download_format_and_ownership(self, skill_env, monkeypatch):
        from fastapi.testclient import TestClient
        from server.app.main import app

        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"x")
        upload_id = commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        out = skill_env / "resumes" / str(student_id) / "opt.docx"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"docx")
        pdf = out.with_suffix(".pdf")
        pdf.write_bytes(b"%PDF-1.4\nok")
        doc_id = resume_store.save_resume_document(
            student_id, "CC_JAVA", "tech", upload_id, out,
            {"changes": [], "rejected": [], "suggestions": []},
            pdf_path=pdf, pdf_status="ready",
        )
        client = TestClient(app)
        r_default = client.get(
            f"/api/resumes/documents/{doc_id}/download", params={"student_id": student_id}
        )
        assert r_default.status_code == 200
        assert "wordprocessingml" in r_default.headers["content-type"]
        r_bad_fmt = client.get(
            f"/api/resumes/documents/{doc_id}/download",
            params={"student_id": student_id, "format": "txt"},
        )
        assert r_bad_fmt.status_code == 422
        r_other = client.get(
            f"/api/resumes/documents/{doc_id}/download",
            params={"student_id": student_id + 999, "format": "pdf"},
        )
        assert r_other.status_code == 403
        r_pdf = client.get(
            f"/api/resumes/documents/{doc_id}/download",
            params={"student_id": student_id, "format": "pdf"},
        )
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"].startswith("application/pdf")


class TestResumeTableMigration:
    def test_ensure_tables_adds_pdf_columns_to_legacy_table(self):
        conn = get_conn()
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS resume_documents ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL,"
                "job_code TEXT NOT NULL, template_id TEXT NOT NULL,"
                "source_upload_id INTEGER DEFAULT 0, output_path TEXT NOT NULL,"
                "diff_json TEXT NOT NULL,"
                "created_at TEXT DEFAULT (datetime('now', 'localtime')))"
            )
            conn.commit()
            resume_store.ensure_resume_tables(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(resume_documents)")}
            assert {"pdf_path", "pdf_status", "pdf_error"} <= cols
        finally:
            conn.close()


class TestPdfWrappedResume:
    def test_parse_keeps_dates_contact_skills_and_projects(self):
        content = parse_resume_text(WRAPPED_RESUME)
        assert content.contact.endswith("广州")
        assert content.education[0].meta == "2022.09 — 2026.06"
        assert content.skills[0].startswith("前端基础：熟练掌握 HTML5")
        assert "TypeScript" in content.skills[0]
        assert content.skills[1].endswith("Next.js")
        assert content.internships[0].meta == "2025.06 — 2025.09"
        assert content.projects and content.projects[0].meta == "2025.02 — 2025.05"
        assert any(b.startswith("实现拖拽布局") for b in content.projects[0].bullets)
        body = "\n".join(p.text for p in Document(io.BytesIO(render_resume_docx("tech", content))).paragraphs)
        assert "• 09" not in body
        assert "• ■" not in body
        assert "2022.09 — 2026.06" in body
        assert "广州" in body

    def test_unchanged_rewrite_not_counted(self):
        content = parse_resume_text(WRAPPED_RESUME)
        original = content.internships[0].bullets[0]
        plan = ResumeRewritePlan(rewrites=[ResumeRewriteItem(
            item_id="internships.0.bullets.0",
            rewritten=original,
            source_quotes=[original[:12]],
        )])
        _, changes, rejected, _ = validate_rewrite_plan(plan, WRAPPED_RESUME, content)
        assert changes == [] and rejected == []


class TestOptimizer:
    CTX = {
        "job": {
            "职位名称": "Java工程师",
            "公司全称": "测试公司",
            "职位描述": "要求熟悉 Spring Boot 与 MySQL，负责后端接口开发",
        },
        "portrait": {"专业技能": ["Java：熟悉", "Spring Boot：熟悉", "MySQL：熟悉"]},
        "match": {"技能匹配": {"matched_skills": ["Java"], "missing_skills": ["MySQL"]}},
    }

    def test_reorder_moves_relevant_bullet_first_without_loss(self):
        content = parse_resume_text(RESUME_TEXT)
        before = content.projects[0].bullets[:]
        new_content, reorders = resume_optimizer.reorder_resume(content, self.CTX)
        assert reorders
        assert "Spring Boot" in new_content.projects[0].bullets[0]
        assert sorted(new_content.projects[0].bullets) == sorted(before)
        assert content.projects[0].bullets == before

    def test_candidates_prioritize_job_relevant_items(self):
        content = parse_resume_text(RESUME_TEXT)
        cands = resume_optimizer.select_rewrite_candidates(content, self.CTX, limit=4)
        assert cands and len(cands) <= 4
        assert any("Spring Boot" in c["text"] for c in cands[:2])

    def test_metrics_shape_and_determinism(self):
        content = parse_resume_text(RESUME_TEXT)
        m1 = resume_optimizer.compute_resume_metrics(content, self.CTX)
        m2 = resume_optimizer.compute_resume_metrics(content, self.CTX)
        assert m1 == m2
        for key in ("keyword_hit_rate", "quantified_rate", "action_verb_rate", "relevant_first_ratio"):
            assert 0 <= m1[key] <= 1
        assert m1["keyword_total"] >= 2


class TestBatchApplySuggestions:
    def test_batch_apply_creates_new_doc_and_marks_states(self, skill_env, monkeypatch):
        from fastapi.testclient import TestClient
        from server.app.main import app

        student_id = _seed_student_and_job()
        staged = stage_resume_file("resume.docx", b"x")
        upload_id = commit_resume_upload(student_id, staged, "resume.docx", RESUME_TEXT)
        out = skill_env / "resumes" / str(student_id) / "opt.docx"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"docx")
        doc_id = resume_store.save_resume_document(
            student_id, "CC_JAVA", "tech", upload_id, out,
            {
                "changes": [],
                "rejected": [],
                "suggestions": [
                    {"section": "专业技能", "text": "建议补充 Docker", "reason": "岗位要求"},
                    {"section": "求职意向", "text": "Java 后端开发工程师", "reason": "贴合岗位"},
                ],
            },
        )
        plan = ResumeRewritePlan(rewrites=[])
        monkeypatch.setattr(resume_skill, "chat_json", lambda *a, **kw: (plan, {}))

        def fake_pdf(src, dst, **kwargs):
            Path(dst).write_bytes(b"%PDF-1.4\nfake")
            return Path(dst)

        monkeypatch.setattr(resume_skill, "convert_docx_to_pdf", fake_pdf)
        client = TestClient(app)
        r_bad = client.post(
            f"/api/resumes/documents/{doc_id}/suggestions/apply",
            json={"student_id": student_id, "items": [{"index": 0, "text": ""}]},
        )
        assert r_bad.status_code == 400
        r_dup = client.post(
            f"/api/resumes/documents/{doc_id}/suggestions/apply",
            json={"student_id": student_id, "items": [
                {"index": 0, "text": "a"}, {"index": 0, "text": "b"},
            ]},
        )
        assert r_dup.status_code == 400
        r = client.post(
            f"/api/resumes/documents/{doc_id}/suggestions/apply",
            json={"student_id": student_id, "items": [
                {"index": 0, "text": "熟悉 Docker 基础命令与容器部署"},
                {"index": 1, "text": "Java 后端开发工程师"},
            ]},
        )
        assert r.status_code == 200
        task_id = r.json()["task_id"]
        task = client.get(f"/api/tasks/{task_id}").json()
        assert task.get("status") == "done" or task.get("result")
        docs = resume_store.list_resume_documents(student_id)
        assert len(docs) >= 2
        new_doc = resume_store.get_resume_document(docs[0]["id"])
        assert new_doc["id"] != doc_id
        text = "\n".join(p.text for p in Document(str(abs_path(new_doc["output_path"]))).paragraphs)
        assert "熟悉 Docker 基础命令与容器部署" in text
        assert "Java 后端开发工程师" in text
        old = resume_store.get_resume_document(doc_id)
        states = old["diff"].get("suggestion_states") or {}
        assert states.get("0", {}).get("status") == "accepted"
        assert states.get("1", {}).get("status") == "accepted"
