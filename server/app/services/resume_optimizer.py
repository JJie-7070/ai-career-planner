# -*- coding: utf-8 -*-
"""简历优化确定性策略：岗位相关性评分、章节内重排、改写候选筛选与前后指标。

全部为纯确定性逻辑（不调用 LLM），可回归测试：
- 只重排、不改写、不删除任何事实；
- 指标用于对比优化前后，让“更优”可量化验证。
"""

import re

from server.app.core.lexicon import get_matcher
from server.app.models.resume import ResumeContent

MAX_REWRITE_CANDIDATES = 12
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
PASSIVE_START_RE = re.compile(r"^(参与|协助|负责|配合|帮助|跟进)")
STRONG_VERB_RE = re.compile(r"(主导|负责|独立|设计|优化|实现|搭建|重构|提升|降低|解决|完成|编写|构建|推动)")
ACTION_START_RE = re.compile(
    r"^(主导|负责|独立|设计|优化|实现|搭建|重构|提升|降低|解决|完成|编写|构建|推动|清洗|分析|组织|开发|制定)"
)
STACK_LINE_RE = re.compile(r"^(技术栈|技术选型)[：:]")
WEAK_WORD_RE = re.compile(r"(进行|相关|一些|等工作|等任务)")
SECTION_PRIORITY = {"projects": 0, "internships": 1, "skills": 2, "campus": 3, "education": 4, "self_eval": 5}


def job_target_skills(ctx: dict) -> list[str]:
    """目标岗位相关技能：画像技能 + JD 扫描技能 + 匹配命中/缺失/要求技能。"""
    matcher = get_matcher()
    out: list[str] = []

    def add(raw: str | None) -> None:
        text = str(raw or "").strip()
        if not text:
            return
        norm = matcher.match_name(text) or text
        if norm and norm not in out:
            out.append(norm)

    job = ctx.get("job") or {}
    portrait = ctx.get("portrait") or {}
    for item in (portrait.get("专业技能") or portrait.get("专业技能要求") or [])[:12]:
        name = str(item).split("：", 1)[0].split(":", 1)[0].strip()
        add(name[:40])
    for name in matcher.scan(str(job.get("职位描述") or "")):
        add(name)
    skill_match = (ctx.get("match") or {}).get("技能匹配") or {}
    for key in ("matched_skills", "missing_skills", "required_skills"):
        for name in (skill_match.get(key) or [])[:12]:
            add(str(name)[:40])
    return out[:30]


def _relevance_score(text: str, target_set: set[str], matcher) -> float:
    raw = text or ""
    hits = set(matcher.scan(raw)) & target_set
    score = len(hits) * 10.0
    if STRONG_VERB_RE.search(raw):
        score += 1.0
    if NUMBER_RE.search(raw):
        score += 2.0
    return score


def _weakness_score(text: str) -> int:
    raw = (text or "").strip()
    if not raw:
        return 0
    score = 0
    if not NUMBER_RE.search(raw):
        score += 1
    if PASSIVE_START_RE.search(raw):
        score += 1
    if len(raw) < 22:
        score += 1
    if len(raw) > 90:
        score += 1
    if WEAK_WORD_RE.search(raw):
        score += 1
    return score


def reorder_resume(content: ResumeContent, ctx: dict) -> tuple[ResumeContent, list[dict]]:
    """按岗位相关度在章节内稳定重排经历与要点；不修改文本、不删除条目。"""
    target_set = set(job_target_skills(ctx))
    matcher = get_matcher()
    new_content = content.model_copy(deep=True)
    reorders: list[dict] = []

    def text_score(text: str) -> float:
        return _relevance_score(text, target_set, matcher)

    def block_score(block) -> float:
        return text_score(block.heading) + sum(text_score(b) for b in block.bullets)

    for section in ("projects", "internships", "campus"):
        blocks = getattr(new_content, section)
        if len(blocks) > 1:
            indexed = list(enumerate(blocks))
            ordered = sorted(indexed, key=lambda it: (-block_score(it[1]), it[0]))
            if [i for i, _ in ordered] != [i for i, _ in indexed]:
                reorders.append({
                    "section": section,
                    "type": "blocks",
                    "before": [b.heading or f"#{i + 1}" for i, b in indexed],
                    "after": [b.heading or f"#{i + 1}" for i, (_, b) in enumerate(ordered)],
                })
                setattr(new_content, section, [b for _, b in ordered])
        for block in getattr(new_content, section):
            if len(block.bullets) <= 1:
                continue
            indexed = list(enumerate(block.bullets))
            ordered = sorted(indexed, key=lambda it: (-text_score(it[1]), it[0]))
            if [i for i, _ in ordered] != [i for i, _ in indexed]:
                reorders.append({
                    "section": section,
                    "type": "bullets",
                    "block": block.heading or "",
                    "before": [t for _, t in indexed],
                    "after": [t for _, t in ordered],
                })
                block.bullets = [t for _, t in ordered]

    if len(new_content.skills) > 1:
        indexed = list(enumerate(new_content.skills))
        ordered = sorted(indexed, key=lambda it: (-text_score(it[1]), it[0]))
        if [i for i, _ in ordered] != [i for i, _ in indexed]:
            reorders.append({
                "section": "skills",
                "type": "items",
                "before": [t for _, t in indexed],
                "after": [t for _, t in ordered],
            })
            new_content.skills = [t for _, t in ordered]
    return new_content, reorders


def select_rewrite_candidates(
    content: ResumeContent, ctx: dict, limit: int = MAX_REWRITE_CANDIDATES
) -> list[dict]:
    """筛选最值得改写的条目：岗位相关度优先，其次表达薄弱度。"""
    target_set = set(job_target_skills(ctx))
    matcher = get_matcher()
    rows: list[dict] = []
    order = 0

    def add(item_id: str, text: str, section: str, is_skill: bool = False) -> None:
        nonlocal order
        raw = (text or "").strip()
        if not raw:
            return
        hits = len(set(matcher.scan(raw)) & target_set)
        rel = _relevance_score(raw, target_set, matcher)
        weak = 0 if is_skill else _weakness_score(raw)
        rows.append({
            "item_id": item_id,
            "text": raw[:320],
            "section": section,
            "skill_hits": hits,
            "relevance": rel,
            "weakness": weak,
            "priority": SECTION_PRIORITY.get(section, 9),
            "order": order,
        })
        order += 1

    for i, s in enumerate(content.skills):
        add(f"skills.{i}", s, "skills", is_skill=True)
    for section in ("projects", "internships", "campus"):
        for bi, block in enumerate(getattr(content, section)):
            for j, bullet in enumerate(block.bullets):
                if re.match(r"^(技术栈|技术选型)[：:]", bullet):
                    continue  # 技术栈行属于信息标注，不改写
                add(f"{section}.{bi}.bullets.{j}", bullet, section)
    if content.self_eval:
        add("self_eval", content.self_eval, "self_eval")

    rows.sort(key=lambda r: (-r["skill_hits"], -r["weakness"], -r["relevance"], r["priority"], r["order"]))
    return rows[:limit]


def _full_text(content: ResumeContent) -> str:
    parts: list[str] = [content.name, content.contact, content.objective, content.self_eval]
    parts.extend(content.skills)
    parts.extend(content.certificates)
    parts.extend(content.other)
    for section in ("education", "projects", "internships", "campus"):
        for block in getattr(content, section):
            parts.extend([block.heading, block.meta])
            parts.extend(block.bullets)
    return "\n".join(p for p in parts if p)


def compute_resume_metrics(content: ResumeContent, ctx: dict) -> dict:
    """优化前后可对比的确定性指标（关键词覆盖 / 量化密度 / 相关经历前置率）。"""
    matcher = get_matcher()
    target_set = set(job_target_skills(ctx))
    full = _full_text(content)
    matched = target_set & set(matcher.scan(full))
    keyword_total = len(target_set)
    keyword_hits = len(matched)

    experience_bullets = [
        b
        for section in ("projects", "internships", "campus")
        for block in getattr(content, section)
        for b in block.bullets
        if not STACK_LINE_RE.match(b)
    ]
    quantified = sum(1 for b in experience_bullets if NUMBER_RE.search(b))
    action_start = sum(1 for b in experience_bullets if ACTION_START_RE.match(b))

    good_sections = 0
    scored_sections = 0
    for section in ("projects", "internships"):
        blocks = getattr(content, section)
        if not blocks:
            continue
        scores = [
            _relevance_score(b.heading, target_set, matcher)
            + sum(_relevance_score(x, target_set, matcher) for x in b.bullets)
            for b in blocks
        ]
        if max(scores, default=0) <= 0:
            continue
        scored_sections += 1
        top_idx = scores.index(max(scores))
        if top_idx == 0:
            good_sections += 1

    return {
        "keyword_hits": keyword_hits,
        "keyword_total": keyword_total,
        "keyword_hit_rate": round(keyword_hits / keyword_total, 4) if keyword_total else 0.0,
        "quantified_bullets": quantified,
        "experience_bullets": len(experience_bullets),
        "quantified_rate": round(quantified / len(experience_bullets), 4) if experience_bullets else 0.0,
        "action_verb_rate": round(action_start / len(experience_bullets), 4) if experience_bullets else 0.0,
        "relevant_first_ratio": round(good_sections / scored_sections, 4) if scored_sections else 1.0,
        "avg_bullet_len": round(
            sum(len(b) for b in experience_bullets) / len(experience_bullets), 1
        ) if experience_bullets else 0.0,
    }
