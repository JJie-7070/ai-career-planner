# -*- coding: utf-8 -*-
"""简历优化 Agent Skill（阶段 C）。

流程：确定性解析原始简历 → 结构化条目 → LLM Writer 输出结构化 diff（只改写已有条目）
→ 确定性事实校验（source_quotes 命中原文、数字/词表技能不得新增）→ 内置模板渲染 docx
→ LibreOffice 转 PDF（失败不阻断 docx，可重试）→ 落 resume_documents（不覆盖原简历）。
建议新增项只进 diff 的 suggestions（待确认），不写入最终简历正文。
"""

import copy
import io
import json
import re
import uuid
from pathlib import Path

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph

from server.app.core.db import ROOT, get_conn
from server.app.core.lexicon import get_matcher
from server.app.core.llm import chat_json
from server.app.models.resume import (
    ResumeBlock,
    ResumeContent,
    ResumeRewritePlan,
)
from server.app.services.resume_optimizer import (
    MAX_REWRITE_CANDIDATES,
    compute_resume_metrics,
    reorder_resume,
    select_rewrite_candidates,
)
from server.app.services.resume_pdf import PdfConvertError, convert_docx_to_pdf
from server.app.services.resume_store import (
    RESUME_DIR,
    abs_path,
    ensure_resume_tables,
    get_resume_document,
    latest_upload,
    save_resume_document,
    update_resume_document_pdf,
    upload_text,
)

TEMPLATE_DIR = ROOT / "server" / "app" / "resources" / "resume_templates"
TEMPLATES = [
    {"id": "tech", "name": "技术研发简洁版", "desc": "经典单栏，按教育—技能—项目—实习顺序排列，适合研发岗"},
    {"id": "campus", "name": "校招通用分节版", "desc": "分节清晰，突出校园经历与实习，适合综合类校招"},
    {"id": "data", "name": "数据算法项目量化版", "desc": "技能与项目前置，适合数据/算法类岗位"},
]
TEMPLATES_BY_ID = {t["id"]: t for t in TEMPLATES}
RESUME_TEMPLATE_VERSION = "2026-12-29-v2"

WRITER_SYSTEM = (
    "你是面向计算机类大学生的简历优化改写助手。必须遵守事实约束：\n"
    "1. 只能对给定「可编辑条目」做重排、提炼、量化表达与关键词对齐，禁止编造任何新经历、新项目、新公司、新职责。\n"
    "2. 禁止新增原文没有的技能名称、证书、奖项、公司/学校名称；禁止新增原文没有的数字（含百分比、时长、数量）。\n"
    "3. 每条改写必须提供 source_quotes：逐字摘录原简历文本中支撑改写的事实片段（至少 1 条，不得改写或缩写引用）。\n"
    "4. 原文没有、但岗位要求相关的补充建议（如建议学习某技能）只能放进 suggestions（待用户确认），不得写进 rewrites。\n"
    "5. item_id 必须逐字来自给定候选改写条目列表；覆盖候选列表中所有与目标岗位直接相关的条目，不要只改写 1-2 条；通过成果前置、动作前置、结构重排、关键词对齐提升表达质量，禁止仅做同义词替换；不改的条目不要输出；仅当候选确实无需调整时 rewrites 才返回空数组。每条改写文本保持单行、简短有力。\n"
    "6. 每条改写的 reason 必须写明对应目标岗位的哪项要求/关键词，便于用户核对改写依据。\n"
    "7. 不要改写求职意向（objective）；如认为求职意向需要调整，只能写入 suggestions 供用户确认。\n"
    "8. 语言为简体中文；只输出符合 schema 的 JSON 对象。"
)

SECTION_HEADERS = (
    ("education", ("教育背景", "教育经历", "教育")),
    ("skills", ("专业技能", "技能清单", "技能")),
    ("projects", ("项目经历", "项目经验", "项目", "个人项目", "科研与项目经历", "科研项目", "竞赛与项目")),
    ("internships", ("实习经历", "工作经历", "实习经验", "实践经历")),
    ("certificates", ("证书与荣誉", "证书", "荣誉", "获奖")),
    ("campus", ("校园经历", "校园实践", "社团", "学生工作")),
    ("self_eval", ("自我评价", "自我总结", "个人评价")),
)
BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-•·*▪●○◆◇■□▫◦]|\d{1,2}[.、)）](?!\d))\s*")
DATE_RANGE_RE = re.compile(
    r"^\s*(?:19|20)\d{2}\s*[.\-/年]\s*\d{1,2}\s*(?:[-—~至]|至今).*"
)
PHONE_RE = re.compile(r"(?:\+?86[-\s]?)?1[3-9]\d{9}")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
CONTACT_LABEL_RE = re.compile(r"^(意向城市|期望城市|期望工作地|期望薪资|到岗时间|目前所在地|现居地)\s*[：:]")
FONT_NAME = "微软雅黑"
THEME_FONT_ATTRS = ("w:asciiTheme", "w:eastAsiaTheme", "w:hAnsiTheme", "w:cstheme")
DARK_RGB = RGBColor(0x2B, 0x2B, 0x2B)
MUTED_RGB = RGBColor(0x55, 0x55, 0x55)
DATE_RGB = RGBColor(0x77, 0x77, 0x77)

MARKER_FIELDS = {
    "education": "{{EDU}}",
    "skills": "{{SKILLS}}",
    "projects": "{{PROJECTS}}",
    "internships": "{{INTERNS}}",
    "certificates": "{{CERTS}}",
    "campus": "{{CAMPUS}}",
    "self_eval": "{{SELF_EVAL}}",
    "other": "{{OTHER}}",
}


class ResumeSkillError(RuntimeError):
    """简历优化可预期失败（模板不存在/无原始简历/解析为空等）。"""


def get_template(template_id: str) -> dict:
    tpl = TEMPLATES_BY_ID.get(template_id or "")
    if tpl is None:
        raise ResumeSkillError(f"模板不存在：{template_id}，可选：{'、'.join(TEMPLATES_BY_ID)}")
    return tpl


# ---------- 确定性解析 ----------


def _clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", (line or "").replace("\u3000", " ")).strip()


def _heading_key(line: str) -> str | None:
    """行文本 → 章节键（去掉常见冒号/标记后的精确或前缀匹配）。"""
    text = BULLET_PREFIX_RE.sub("", _clean_line(line)).rstrip("：:").strip()
    for key, names in SECTION_HEADERS:
        if text in names:
            return key
    return None


def _merge_wrapped_lines(lines: list[str]) -> list[str]:
    """合并 PDF 抽取产生的断行续写，避免一条要点/技能被拆成多行碎片。"""
    merged: list[str] = []
    for raw in lines:
        clean = _clean_line(raw)
        if not clean:
            continue
        if not merged:
            merged.append(clean)
            continue
        prev = merged[-1]
        prev_text = BULLET_PREFIX_RE.sub("", prev).strip()
        starts_new = (
            bool(BULLET_PREFIX_RE.match(clean))
            or bool(DATE_RANGE_RE.match(clean))
            or bool(CONTACT_LABEL_RE.match(clean))
            or bool(re.match(r"^(?:GPA|主修|技术栈|技术选型|[A-Z]{2,}\b)", clean))
            or (len(clean) <= 32 and not re.search(r"[，,；;。：:]", clean))
        )
        prev_ends = bool(re.search(r"[。；;！!？?]$", prev_text))
        dangling = prev_text.endswith(("与", "和", "及", "、", "/", "，", ",", "（", "("))
        prev_long = len(prev_text) >= 42
        if not prev_ends and (dangling or (not starts_new and (prev_long or bool(BULLET_PREFIX_RE.match(prev))))):
            needs_space = (
                (clean[:1].isascii() and clean[:1].isalnum())
                or prev_text.endswith(("/", "与", "和", "及"))
            )
            merged[-1] = prev.rstrip() + (" " if needs_space else "") + clean
        else:
            merged.append(clean)
    return merged


def _parse_blocks(lines: list[str]) -> list[ResumeBlock]:
    blocks: list[ResumeBlock] = []
    current: ResumeBlock | None = None
    for raw in lines:
        clean = _clean_line(raw)
        if not clean:
            continue
        if DATE_RANGE_RE.match(clean):
            text = clean.strip()
            if current is None:
                current = ResumeBlock(heading="", meta=text)
                blocks.append(current)
            elif not current.meta:
                current.meta = text
            else:
                current.meta = f"{current.meta}；{text}"
            continue
        has_marker = bool(BULLET_PREFIX_RE.match(raw))
        text = BULLET_PREFIX_RE.sub("", clean).strip()
        if not text:
            continue
        if has_marker:
            if current is None:
                current = ResumeBlock(heading="", bullets=[text])
                blocks.append(current)
            else:
                current.bullets.append(text)
            continue
        if re.match(r"^(技术栈|技术选型)[：:]", text):
            if current is None:
                current = ResumeBlock(heading="", bullets=[text])
                blocks.append(current)
            else:
                current.bullets.append(text)
            continue
        short_no_punct = len(text) <= 30 and not re.search(r"[，。；,;：:]", text)
        if current is None:
            current = ResumeBlock(heading=text)
            blocks.append(current)
        elif short_no_punct:
            current = ResumeBlock(heading=text)
            blocks.append(current)
        else:
            current.bullets.append(text)
    return blocks


def parse_resume_text(text: str) -> ResumeContent:
    """确定性解析：按章节标题切分，抽取头部信息、条块与列表条目。"""
    lines = _merge_wrapped_lines((text or "").replace("\r", "\n").split("\n"))
    content = ResumeContent()
    if not lines:
        return content
    header_lines: list[str] = []
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        key = _heading_key(line)
        if key:
            current = key
            sections.setdefault(key, [])
            continue
        if current is None:
            header_lines.append(line)
        else:
            sections[current].append(line)

    # 头部信息：姓名 / 联系方式 / 求职意向（联系方式续行并入 contact，避免误当求职意向）
    last_header_kind = ""
    for line in header_lines:
        clean = _clean_line(line)
        if not content.name and len(clean) <= 20 and not PHONE_RE.search(clean) and not EMAIL_RE.search(clean) and "求职" not in clean:
            content.name = clean
            last_header_kind = "name"
            continue
        if "求职意向" in clean or "应聘" in clean:
            content.objective = re.sub(r"^(求职意向|应聘岗位|应聘)[：:]\s*", "", clean).strip()
            last_header_kind = "objective"
            continue
        if CONTACT_LABEL_RE.match(clean):
            # 意向城市/到岗时间等标签独立成行，避免长联系行把“意向城市”拆词换行
            if content.contact:
                content.contact = content.contact + "\n" + clean
                content.contact_lines.append(clean)
            else:
                content.contact = clean
                content.contact_lines = [clean]
            last_header_kind = "contact"
            continue
        if PHONE_RE.search(clean) or EMAIL_RE.search(clean) or "电话" in clean or "邮箱" in clean or "|" in clean or "｜" in clean:
            if content.contact:
                content.contact = (content.contact + " ｜ " + clean).strip(" ｜")
                if content.contact_lines:
                    content.contact_lines[-1] = (content.contact_lines[-1] + " ｜ " + clean).strip(" ｜")
                else:
                    content.contact_lines = [content.contact]
            else:
                content.contact = clean
                content.contact_lines = [clean]
            last_header_kind = "contact"
            continue
        if last_header_kind == "contact" and len(clean) <= 24:
            joiner = " " if content.contact.endswith(("/", "｜", "|")) else ""
            content.contact = content.contact + joiner + clean
            if content.contact_lines:
                content.contact_lines[-1] = content.contact_lines[-1] + joiner + clean
            else:
                content.contact_lines = [content.contact]
            continue
        content.other.append(clean)
        last_header_kind = "other"

    for key, body in sections.items():
        merged_body = _merge_wrapped_lines(body)
        if key in ("education", "projects", "internships", "campus"):
            setattr(content, key, _parse_blocks(merged_body))
        elif key == "skills":
            entries: list[str] = []
            for line in merged_body:
                clean = BULLET_PREFIX_RE.sub("", _clean_line(line)).strip()
                if not clean:
                    continue
                has_colon = ("：" in clean) or (":" in clean)
                if has_colon or len(clean) > 30 or re.search(r"(熟悉|掌握|了解|熟练)", clean):
                    entries.append(clean)
                else:
                    entries.extend(s.strip() for s in re.split(r"[、；;，,]", clean) if s.strip())
            content.skills = entries
        elif key == "certificates":
            content.certificates = [
                BULLET_PREFIX_RE.sub("", _clean_line(line)).strip()
                for line in merged_body
                if BULLET_PREFIX_RE.sub("", _clean_line(line)).strip()
            ]
        elif key == "self_eval":
            content.self_eval = "".join(_clean_line(x) for x in merged_body).strip()
    return content


# ---------- 可编辑条目与 diff 应用 ----------


def flatten_items(content: ResumeContent) -> dict[str, str]:
    """结构化简历 → 可编辑条目字典（item_id → 原文文本）。"""
    items: dict[str, str] = {}
    if content.objective:
        items["objective"] = content.objective
    if content.self_eval:
        items["self_eval"] = content.self_eval
    for i, s in enumerate(content.skills):
        items[f"skills.{i}"] = s
    for i, c in enumerate(content.certificates):
        items[f"certificates.{i}"] = c
    for section in ("education", "projects", "internships", "campus"):
        for bi, block in enumerate(getattr(content, section)):
            if block.heading:
                items[f"{section}.{bi}.heading"] = block.heading
            if block.meta:
                items[f"{section}.{bi}.meta"] = block.meta
            for j, bullet in enumerate(block.bullets):
                items[f"{section}.{bi}.bullets.{j}"] = bullet
    return items


def _set_item(content: ResumeContent, item_id: str, value: str) -> bool:
    """按 item_id 写回结构化简历；不存在返回 False。"""
    if item_id == "objective":
        content.objective = value
        return True
    if item_id == "self_eval":
        content.self_eval = value
        return True
    m = re.fullmatch(r"skills\.(\d+)", item_id)
    if m and int(m.group(1)) < len(content.skills):
        content.skills[int(m.group(1))] = value
        return True
    m = re.fullmatch(r"certificates\.(\d+)", item_id)
    if m and int(m.group(1)) < len(content.certificates):
        content.certificates[int(m.group(1))] = value
        return True
    m = re.fullmatch(r"(education|projects|internships|campus)\.(\d+)\.(heading|meta|bullets\.(\d+))", item_id)
    if not m:
        return False
    section, bi, field = m.group(1), int(m.group(2)), m.group(3)
    blocks = getattr(content, section)
    if bi >= len(blocks):
        return False
    block = blocks[bi]
    if field == "heading":
        block.heading = value
        return True
    if field == "meta":
        block.meta = value
        return True
    bj = int(m.group(4))
    if bj >= len(block.bullets):
        return False
    block.bullets[bj] = value
    return True


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", "", (text or "")).lower()


def validate_rewrite_plan(
    plan: ResumeRewritePlan, original_text: str, content: ResumeContent
) -> tuple[ResumeContent, list[dict], list[dict], list[dict]]:
    """事实校验并应用改写。

    通过条件：item_id 存在且未重复；source_quotes 至少一条且每条逐字命中原文；
    rewritten 中的数字与词表技能均能在原文找到；长度合理。
    返回 (新简历, 已应用 changes, 被拒绝 rejected, 建议 suggestions)。
    """
    new_content = content.model_copy(deep=True)
    original_norm = _norm_ws(original_text)
    original_numbers = set(NUMBER_RE.findall(original_text or ""))
    matcher = get_matcher()
    original_skills = set(matcher.scan(original_text or ""))
    valid_ids = set(flatten_items(content))
    seen: set[str] = set()
    changes: list[dict] = []
    rejected: list[dict] = []
    suggestions: list[dict] = []

    def reject(item_id: str, rewritten: str, reason: str) -> None:
        rejected.append({
            "item_id": item_id,
            "original": flatten_items(content).get(item_id, ""),
            "rewritten": rewritten,
            "reason": reason,
        })

    for rw in plan.rewrites:
        item_id = (rw.item_id or "").strip()
        rewritten = (rw.rewritten or "").strip()
        if item_id not in valid_ids:
            reject(item_id, rewritten, "条目不存在")
            continue
        if item_id in seen:
            reject(item_id, rewritten, "重复改写同一条目")
            continue
        if item_id == "objective":
            # 模板已自带「求职意向：」前缀，这里去掉模型可能带回的标签避免渲染重复
            rewritten = re.sub(r"^(求职意向|应聘岗位|应聘)\s*[：:]\s*", "", rewritten).strip()
        if not rewritten:
            reject(item_id, rewritten, "改写文本为空")
            continue
        original_item = flatten_items(content)[item_id]
        if item_id == "objective" and _norm_ws(rewritten) != _norm_ws(original_item):
            # 职业意向不由模型直接改写，转为待用户确认的建议
            suggestions.append({
                "section": "求职意向",
                "text": rewritten,
                "reason": rw.reason.strip() or "根据目标岗位调整求职意向，请确认是否采用",
            })
            continue
        if _norm_ws(rewritten) == _norm_ws(original_item):
            # 原样未变的条目不计入 changes，避免“9 条改写实际无改动”的误导
            continue
        if len(rewritten) > max(180, len(original_item) * 3):
            reject(item_id, rewritten, "改写文本长度异常")
            continue
        quotes = [q.strip() for q in (rw.source_quotes or []) if q and len(q.strip()) >= 2]
        if not quotes:
            reject(item_id, rewritten, "缺少原文事实摘录")
            continue
        bad_quote = next((q for q in quotes if _norm_ws(q) not in original_norm), None)
        if bad_quote:
            reject(item_id, rewritten, f"事实摘录未在原文找到：{bad_quote[:30]}")
            continue
        new_numbers = set(NUMBER_RE.findall(rewritten)) - original_numbers
        if new_numbers:
            reject(item_id, rewritten, f"出现原文没有的数字：{'、'.join(sorted(new_numbers)[:3])}")
            continue
        new_skills = set(matcher.scan(rewritten)) - original_skills
        if new_skills:
            reject(item_id, rewritten, f"出现原文没有的技能：{'、'.join(sorted(new_skills)[:3])}")
            continue
        if not _set_item(new_content, item_id, rewritten):
            reject(item_id, rewritten, "条目定位失败")
            continue
        seen.add(item_id)
        changes.append({
            "item_id": item_id,
            "original": flatten_items(content)[item_id],
            "rewritten": rewritten,
            "source_quotes": quotes,
            "reason": rw.reason.strip(),
        })

    suggestions.extend(
        {"section": s.section.strip(), "text": s.text.strip(), "reason": s.reason.strip()}
        for s in plan.suggestions
        if s.text and s.text.strip()
    )
    return new_content, changes, rejected, suggestions[:10]


# ---------- LLM 上下文与调用 ----------


def _load_job_context(student_id: int, job_code: str) -> dict:
    conn = get_conn()
    try:
        ensure_resume_tables(conn)
        job_row = conn.execute(
            "SELECT 职位名称, 公司全称, 职位描述, 所属行业, 薪资范围 FROM jobs WHERE 职位编码 = ?",
            (job_code,),
        ).fetchone()
        portrait_row = conn.execute(
            "SELECT portrait_json FROM job_portraits WHERE job_code = ?", (job_code,)
        ).fetchone()
        student_row = conn.execute("SELECT id FROM students WHERE id = ?", (int(student_id),)).fetchone()
    finally:
        conn.close()
    if student_row is None:
        raise ResumeSkillError(f"学生画像不存在：{student_id}")
    if job_row is None:
        raise ResumeSkillError(f"岗位不存在：{job_code}")
    portrait = {}
    if portrait_row is not None:
        try:
            portrait = json.loads(portrait_row["portrait_json"] or "{}")
        except ValueError:
            portrait = {}
    match_result = None
    try:
        from server.app.services.match_store import get_latest_match

        latest = get_latest_match(int(student_id), job_code)
        match_result = latest["result"] if latest else None
    except Exception:  # noqa: BLE001 匹配历史缺失不影响简历优化
        match_result = None
    return {"job": dict(job_row), "portrait": portrait, "match": match_result or {}}


def build_rewrite_prompt(
    content: ResumeContent,
    original_text: str,
    ctx: dict,
    candidates: list[dict] | None = None,
) -> str:
    job = ctx["job"]
    portrait = ctx["portrait"]
    match = ctx.get("match") or {}
    if candidates is None:
        candidates = select_rewrite_candidates(content, ctx, limit=MAX_REWRITE_CANDIDATES)
    editable = [
        {"item_id": c["item_id"], "text": c["text"], "section": c.get("section", "")}
        for c in candidates
    ]
    portrait_skills = []
    for item in (portrait.get("专业技能") or portrait.get("专业技能要求") or [])[:8]:
        text = str(item).split("：", 1)[0].split(":", 1)[0].strip()
        if text:
            portrait_skills.append(text[:40])
    skill_match = match.get("技能匹配") or {}
    return (
        "## 目标岗位\n"
        f"职位名称：{job.get('职位名称', '')}\n公司：{job.get('公司全称', '')}\n"
        f"岗位画像技能要求：{json.dumps(portrait_skills, ensure_ascii=False)}\n"
        f"匹配缺失技能：{json.dumps(skill_match.get('missing_skills', [])[:8], ensure_ascii=False)}\n"
        f"匹配命中技能：{json.dumps(skill_match.get('matched_skills', [])[:8], ensure_ascii=False)}\n"
        f"职位描述摘录：\n{str(job.get('职位描述') or '')[:1500]}\n\n"
        "## 候选改写条目（已按岗位相关度筛选；item_id → 当前文本）\n"
        f"{json.dumps(editable, ensure_ascii=False)}\n\n"
        "## 原始简历文本（事实摘录必须逐字来自这里）\n"
        f"{original_text[:6000]}\n\n"
        "## 输出要求\n"
        "输出 JSON：{\"rewrites\": [{\"item_id\": str, \"rewritten\": str, "
        "\"source_quotes\": [str], \"reason\": str}], "
        "\"suggestions\": [{\"section\": str, \"text\": str, \"reason\": str}]}\n"
        f"rewrites 最多 {MAX_REWRITE_CANDIDATES} 条；覆盖候选列表中所有与目标岗位直接相关的条目，不要只改写 1-2 条；"
        "禁止只做同义词替换，需通过成果前置、动作前置、结构重排或关键词对齐提升表达质量；"
        "确实没有合适改写时 rewrites 返回空数组；suggestions 最多 5 条。"
    )


# ---------- docx 模板渲染 ----------


def _apply_font(run) -> None:
    """显式写死中英文字体，清除主题字体属性，防止导出 PDF 时回退到等线/MS-Gothic。"""
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    for attr in THEME_FONT_ATTRS:
        key = qn(attr)
        if key in rfonts.attrib:
            del rfonts.attrib[key]
    for attr in ("w:ascii", "w:eastAsia", "w:hAnsi", "w:cs"):
        rfonts.set(qn(attr), FONT_NAME)


def _add_run(
    para: Paragraph, text: str, size: float, color: RGBColor | None = None, bold: bool = False
):
    run = para.add_run(text)
    run.font.size = Pt(size)
    if color is not None:
        run.font.color.rgb = color
    if bold:
        run.bold = True
    _apply_font(run)
    return run


def _add_cert_border(run, color_hex: str) -> None:
    """证书标签描边（run 级边框，导出 PDF 呈胶囊标签观感）。"""
    rpr = run._r.get_or_add_rPr()
    bdr = OxmlElement("w:bdr")
    bdr.set(qn("w:val"), "single")
    bdr.set(qn("w:sz"), "4")
    bdr.set(qn("w:space"), "3")
    bdr.set(qn("w:color"), color_hex)
    rpr.append(bdr)


def _add_bullet_runs(para: Paragraph, text: str, skill: bool = False) -> None:
    _add_run(para, "■", 5.5, DARK_RGB)
    _add_run(para, "\t", 9.4, DARK_RGB)
    if skill:
        m = re.match(r"^([^：:]{1,14})([：:])\s*(.+)$", text)
        if m:
            _add_run(para, m.group(1) + m.group(2), 9.4, DARK_RGB, bold=True)
            _add_run(para, m.group(3), 9.4, DARK_RGB)
            return
    _add_run(para, text, 9.4, DARK_RGB)


def _set_paragraph_text(para: Paragraph, text: str, base_rpr=None) -> None:
    """清空段落 runs 并写入单 run 文本，保留段落样式与基础 run 字体。"""
    for r in list(para._p.findall(qn("w:r"))):
        para._p.remove(r)
    run = para.add_run(text)
    if base_rpr is not None:
        run._r.insert(0, copy.deepcopy(base_rpr))
    _apply_font(run)


def _replace_inline_tokens(doc: Document, mapping: dict[str, str]) -> None:
    for para in doc.paragraphs:
        text = para.text or ""
        if not any(tok in text for tok in mapping):
            continue
        new_text = text
        for tok, val in mapping.items():
            new_text = new_text.replace(tok, val or "")
        base_rpr = para.runs[0]._r.find(qn("w:rPr")) if para.runs else None
        _set_paragraph_text(para, new_text, base_rpr)


def _replace_marker(
    doc: Document,
    token: str,
    items: list[tuple],
    accent: RGBColor,
    accent_hex: str,
) -> None:
    """把含 token 的占位段落替换为结构化内容段落（克隆占位段落以继承模板样式）。"""
    for para in list(doc.paragraphs):
        if token not in (para.text or ""):
            continue
        parent = para._p.getparent()
        if not items:
            prev_p = para._p.getprevious()
            if prev_p is not None and prev_p.tag == qn("w:p"):
                prev_para = Paragraph(prev_p, para._parent)
                try:
                    if prev_para.style and prev_para.style.name.startswith("Heading"):
                        parent.remove(prev_p)
                except Exception:  # noqa: BLE001
                    pass
            parent.remove(para._p)
            return
        clean_p = copy.deepcopy(para._p)
        for r in list(clean_p.findall(qn("w:r"))):
            clean_p.remove(r)
        idx = list(parent).index(para._p)
        new_els = []

        def make_para() -> Paragraph:
            el = copy.deepcopy(clean_p)
            new_els.append(el)
            return Paragraph(el, para._parent)

        if token == "{{CERTS}}":
            # 证书/荣誉合并为一行标签流，带主题色描边
            p = make_para()
            p.paragraph_format.space_before = Pt(2)
            for i, item in enumerate(items):
                text = item[1]
                if i > 0:
                    _add_run(p, "  ", 8.6)
                run = _add_run(p, f"  {text}  ", 8.6, accent)
                _add_cert_border(run, accent_hex)
        else:
            for item in items:
                kind = item[0]
                if kind == "item_header":
                    title, meta = item[1], item[2]
                    p = make_para()
                    p.paragraph_format.space_before = Pt(2)
                    p.paragraph_format.keep_with_next = True
                    p.paragraph_format.tab_stops.add_tab_stop(Cm(18.0), WD_TAB_ALIGNMENT.RIGHT)
                    if title:
                        _add_run(p, title, 9.8, DARK_RGB, bold=True)
                    if meta:
                        if title:
                            _add_run(p, "\t", 8.6)
                        _add_run(p, meta, 8.6, DATE_RGB)
                elif kind == "stack":
                    p = make_para()
                    p.paragraph_format.space_before = Pt(1)
                    p.paragraph_format.keep_with_next = True
                    _add_run(p, item[1], 8.6, accent)
                elif kind in ("skill", "bullet"):
                    p = make_para()
                    p.paragraph_format.left_indent = Pt(12)
                    p.paragraph_format.first_line_indent = Pt(-12)
                    p.paragraph_format.tab_stops.add_tab_stop(Pt(12))
                    _add_bullet_runs(p, item[1], skill=(kind == "skill"))
                else:
                    p = make_para()
                    _add_run(p, item[1], 9.4, DARK_RGB)
        for i, el in enumerate(new_els):
            parent.insert(idx + i, el)
        parent.remove(para._p)
        return


def _render_sections(content: ResumeContent) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {}
    for section, field in (
        ("education", "education"),
        ("projects", "projects"),
        ("internships", "internships"),
        ("campus", "campus"),
    ):
        items: list[tuple] = []
        for block in getattr(content, field):
            if block.heading or block.meta:
                items.append(("item_header", block.heading, block.meta))
            for b in block.bullets:
                if re.match(r"^(技术栈|技术选型)[：:]", b):
                    items.append(("stack", b))
                elif section == "education":
                    items.append(("plain", b))
                else:
                    items.append(("bullet", b))
        out[section] = items
    out["skills"] = [("skill", s) for s in content.skills]
    out["certificates"] = [("cert", c) for c in content.certificates]
    out["self_eval"] = [("plain", content.self_eval)] if content.self_eval else []
    out["other"] = [("bullet", o) for o in content.other]
    return out


def render_resume_docx(template_id: str, content: ResumeContent) -> bytes:
    """结构化简历 × 内置模板 → docx bytes（不修改原文件）。"""
    tpl = get_template(template_id)
    path = TEMPLATE_DIR / f"{tpl['id']}.docx"
    if not path.exists():
        raise ResumeSkillError(f"模板文件缺失：{tpl['id']}.docx（请运行 scripts/build_resume_templates.py）")
    doc = Document(str(path))
    accent = doc.styles["Heading 1"].font.color.rgb or RGBColor(0x2F, 0x5B, 0x8F)
    accent_hex = str(accent)
    _replace_inline_tokens(doc, {
        "{{姓名}}": content.name or "姓名",
        "{{联系方式}}": content.contact or "",
        "{{求职意向}}": content.objective or "",
    })
    rendered = _render_sections(content)
    for token, key in (
        ("{{EDU}}", "education"),
        ("{{SKILLS}}", "skills"),
        ("{{PROJECTS}}", "projects"),
        ("{{INTERNS}}", "internships"),
        ("{{CERTS}}", "certificates"),
        ("{{CAMPUS}}", "campus"),
        ("{{SELF_EVAL}}", "self_eval"),
        ("{{OTHER}}", "other"),
    ):
        _replace_marker(doc, token, rendered[key], accent, accent_hex)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------- 产物质量自检 ----------


def _docx_font_warnings(doc: Document) -> list[str]:
    warnings: list[str] = []
    for name in ("Normal", "Title", "Heading 1"):
        style = doc.styles[name]
        rpr = style.element.find(qn("w:rPr"))
        rfonts = rpr.find(qn("w:rFonts")) if rpr is not None else None
        if rfonts is None:
            warnings.append(f"样式「{name}」未显式设置字体")
            continue
        for attr in THEME_FONT_ATTRS:
            if qn(attr) in rfonts.attrib:
                warnings.append(f"样式「{name}」仍含主题字体属性 {attr}")
        if rfonts.get(qn("w:eastAsia")) != FONT_NAME:
            warnings.append(f"样式「{name}」中文字体不是{FONT_NAME}")
    return warnings


def validate_rendered_docx(doc_bytes: bytes, content: ResumeContent) -> dict:
    """校验生成的 Word：无占位符、关键字段齐全、样式字体已显式指定。"""
    warnings: list[str] = []
    doc = Document(io.BytesIO(doc_bytes))
    full = "\n".join(p.text or "" for p in doc.paragraphs)
    norm = re.sub(r"\s+", "", full)
    if "{{" in full or "}}" in full:
        warnings.append("Word 文档仍残留模板占位符")
    if content.name and re.sub(r"\s+", "", content.name) not in norm:
        warnings.append("Word 文档缺少姓名")
    contact_lines = content.contact_lines or [x for x in (content.contact or "").splitlines() if x.strip()]
    for line in contact_lines[:2]:
        key = re.sub(r"\s+", "", line)
        if key and key not in norm:
            warnings.append(f"Word 文档缺少联系方式片段：{line[:14]}")
    if content.objective and re.sub(r"\s+", "", content.objective) not in norm:
        warnings.append("Word 文档缺少求职意向")
    if content.skills and not any(re.sub(r"\s+", "", s) in norm for s in content.skills):
        warnings.append("Word 文档缺少专业技能内容")
    font_warnings = _docx_font_warnings(doc)
    warnings.extend(font_warnings)
    return {
        "ok": not warnings,
        "warnings": warnings,
        "font_ok": not font_warnings,
        "paragraphs": len(doc.paragraphs),
    }


def validate_pdf_output(pdf_path: Path, content: ResumeContent) -> dict:
    """校验导出的 PDF：页数、占位符与关键字段（复用现有 pypdf 依赖）。"""
    warnings: list[str] = []
    pages = 0
    text = ""
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        pages = len(reader.pages)
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # noqa: BLE001 自检失败不阻断产物
        return {
            "ok": False,
            "pages": 0,
            "warnings": [f"PDF 自检失败：{type(exc).__name__}"],
        }
    norm = re.sub(r"\s+", "", text)
    if "{{" in text or "}}" in text:
        warnings.append("PDF 文档仍残留模板占位符")
    if content.name and re.sub(r"\s+", "", content.name) not in norm:
        warnings.append("PDF 文档缺少姓名")
    if pages > 1:
        warnings.append(f"PDF 共 {pages} 页，超过单页建议：可精简内容或选择更紧凑模板")
    if pages == 0:
        warnings.append("PDF 页数异常")
    return {"ok": not warnings, "pages": pages, "warnings": warnings}


# ---------- 任务主体 ----------


def _apply_confirmed_changes(
    content: ResumeContent,
    changes: list[dict],
    objective_override: str | None,
    confirmed_supplements: list[dict] | None,
) -> None:
    """把用户确认的新意向/补充事实确定性写入新简历（来源标记 user_confirmed）。"""
    if objective_override:
        old_obj = content.objective or ""
        new_obj = str(objective_override).strip()
        if new_obj and new_obj != old_obj:
            content.objective = new_obj
            changes.insert(0, {
                "item_id": "objective",
                "original": old_obj,
                "rewritten": new_obj,
                "source_quotes": [],
                "reason": "用户确认调整求职意向",
                "user_confirmed": True,
            })
    for idx, sup in enumerate(confirmed_supplements or []):
        section = str((sup or {}).get("section") or "")
        text = str((sup or {}).get("text") or "").strip()
        if not text:
            continue
        item_id = f"user_confirmed.{idx}"
        if "技能" in section or "skills" in section.lower():
            content.skills.append(text)
            label = "用户确认补充技能"
        elif "项目" in section or "projects" in section.lower():
            content.projects.append(ResumeBlock(heading="补充项目经历", bullets=[text]))
            label = "用户确认补充项目经历"
        elif "实习" in section or "internship" in section.lower():
            content.internships.append(ResumeBlock(heading="补充实习经历", bullets=[text]))
            label = "用户确认补充实习经历"
        elif "证书" in section or "cert" in section.lower():
            content.certificates.append(text)
            label = "用户确认补充证书"
        else:
            content.other.append(text)
            label = "用户确认补充内容"
        changes.append({
            "item_id": item_id,
            "original": "",
            "rewritten": text,
            "source_quotes": [],
            "reason": label,
            "user_confirmed": True,
        })


def run_optimize_task(
    student_id: int,
    job_code: str,
    template_id: str,
    source_upload_id: int | None = None,
    progress=None,
    objective_override: str | None = None,
    confirmed_supplements: list[dict] | None = None,
    accepted_from: dict | None = None,
) -> dict:
    """简历优化异步任务主体：解析 → LLM 改写 → 事实校验 → 渲染 → 落库。

    objective_override / confirmed_supplements：用户采纳建议后确认的新意向或真实补充，
    由用户显式确认后写入新简历（不覆盖原简历），并在 diff 中标记 user_confirmed。
    """
    _progress = progress or (lambda p, s="": None)
    tpl = get_template(template_id)
    _progress(8, "读取原始简历")
    upload = latest_upload(student_id)
    if upload is None or (source_upload_id and upload["id"] != source_upload_id):
        if source_upload_id:
            upload = latest_upload(student_id)
        if upload is None:
            raise ResumeSkillError("当前学生还没有保存的原始简历，请先在我的画像上传简历")
    original_text = upload_text(upload)
    if len(re.sub(r"\s+", "", original_text)) < 10:
        raise ResumeSkillError("原始简历文本为空，无法优化")
    content = parse_resume_text(original_text)
    if not flatten_items(content):
        raise ResumeSkillError("未能从原始简历解析出可改写条目，请检查简历格式")

    _progress(20, "读取目标岗位要求")
    ctx = _load_job_context(student_id, job_code)
    before_metrics = compute_resume_metrics(content, ctx)
    candidates = select_rewrite_candidates(content, ctx, limit=MAX_REWRITE_CANDIDATES)
    _progress(35, "筛选岗位相关条目并优化表达（约 10-30 秒）")
    prompt = build_rewrite_prompt(content, original_text, ctx, candidates=candidates)
    plan, _meta = chat_json(
        prompt, ResumeRewritePlan, system=WRITER_SYSTEM, temperature=0.2, thinking=False, cache=True
    )
    _progress(65, "核对改写是否有原文依据")
    new_content, changes, rejected, suggestions = validate_rewrite_plan(plan, original_text, content)
    _apply_confirmed_changes(new_content, changes, objective_override, confirmed_supplements)
    _progress(72, "按岗位相关度重排经历顺序")
    new_content, reorders = reorder_resume(new_content, ctx)
    after_metrics = compute_resume_metrics(new_content, ctx)
    _progress(80, "生成 Word 文档")
    doc_bytes = render_resume_docx(template_id, new_content)
    docx_validation = validate_rendered_docx(doc_bytes, new_content)
    out_dir = RESUME_DIR / str(int(student_id))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"optimized_{uuid.uuid4().hex[:12]}.docx"
    out_path.write_bytes(doc_bytes)
    _progress(88, "导出 PDF")
    pdf_path: Path | None = out_path.with_suffix(".pdf")
    pdf_status = "ready"
    pdf_error = ""
    pdf_validation: dict = {"ok": False, "pages": 0, "warnings": ["PDF 未生成"]}
    try:
        convert_docx_to_pdf(out_path, pdf_path)
        pdf_validation = validate_pdf_output(pdf_path, new_content)
    except Exception as exc:  # noqa: BLE001 PDF 失败不阻断 docx 结果
        pdf_path.unlink(missing_ok=True)
        pdf_path = None
        pdf_status = "failed"
        pdf_error = str(exc)[:300]
    _progress(94, "保存优化结果")
    validation_warnings = list(docx_validation.get("warnings") or [])
    validation_warnings.extend(pdf_validation.get("warnings") or [])
    diff = {
        "template_id": template_id,
        "template_name": tpl["name"],
        "template_version": RESUME_TEMPLATE_VERSION,
        "job_code": job_code,
        "source_upload_id": upload["id"],
        "changes": changes,
        "rejected": rejected,
        "suggestions": suggestions,
        "reorder": reorders,
        "metrics": {"before": before_metrics, "after": after_metrics},
        "validation": {
            "ok": not validation_warnings,
            "docx": docx_validation,
            "pdf": pdf_validation,
            "warnings": validation_warnings,
        },
    }
    if accepted_from:
        diff["accepted_from"] = accepted_from
    try:
        doc_id = save_resume_document(
            student_id, job_code, template_id, upload["id"], out_path, diff,
            pdf_path=pdf_path, pdf_status=pdf_status, pdf_error=pdf_error,
        )
        if accepted_from:
            try:
                from server.app.services.resume_store import update_suggestion_state

                indices: list[int] = []
                if accepted_from.get("suggestion_indices"):
                    indices = [int(x) for x in accepted_from["suggestion_indices"]]
                elif "suggestion_index" in accepted_from:
                    indices = [int(accepted_from["suggestion_index"])]
                for idx in indices:
                    update_suggestion_state(
                        int(accepted_from["document_id"]),
                        idx,
                        "accepted",
                    )
            except Exception:  # noqa: BLE001 状态回写失败不影响新简历产物
                pass
    except Exception:
        out_path.unlink(missing_ok=True)
        if pdf_path is not None:
            pdf_path.unlink(missing_ok=True)
        raise
    _progress(99, "完成")
    return {
        "document_id": doc_id,
        "student_id": int(student_id),
        "job_code": job_code,
        "职位名称": ctx["job"].get("职位名称", ""),
        "公司全称": ctx["job"].get("公司全称", ""),
        "template_id": template_id,
        "template_name": tpl["name"],
        "changes": len(changes),
        "changes_count": len(changes),
        "rejected": len(rejected),
        "suggestions": len(suggestions),
        "reordered": len(reorders),
        "warnings": len(validation_warnings),
        "pdf_status": pdf_status,
        "pdf_available": pdf_status == "ready",
        "依据": f"resume_document #{doc_id}",
    }


def regenerate_resume_pdf(doc_id: int) -> dict:
    """基于已生成的 docx 重新导出 PDF 并回写状态（PDF 失败后的重试入口）。"""
    doc = get_resume_document(doc_id)
    if doc is None:
        raise ResumeSkillError(f"优化简历不存在：{doc_id}")
    docx_path = abs_path(doc["output_path"])
    if not docx_path.exists():
        raise ResumeSkillError("优化简历 Word 文件已丢失，请重新生成简历")
    pdf_path = docx_path.with_suffix(".pdf")
    try:
        convert_docx_to_pdf(docx_path, pdf_path)
    except PdfConvertError as exc:
        update_resume_document_pdf(doc_id, None, "failed", str(exc))
        raise
    except Exception as exc:  # noqa: BLE001
        update_resume_document_pdf(doc_id, None, "failed", str(exc))
        raise PdfConvertError(f"PDF 转换失败：{exc}") from exc
    updated = update_resume_document_pdf(doc_id, pdf_path, "ready", "")
    if updated is None:
        raise ResumeSkillError(f"优化简历不存在：{doc_id}")
    return updated
