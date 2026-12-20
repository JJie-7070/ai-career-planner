# -*- coding: utf-8 -*-
"""模拟面试知识检索与高频题库（P2）：本地知识库检索 + 技能题库提示。

- retrieve_knowledge：从 docs/knowledge/*.md 按章节切块，按问题/技能关键词重叠度检索，
  返回带标题与章节的片段，供评估生成“参考答法”时引用来源、约束幻觉。
- suggest_questions：从 data/processed/interview_question_bank.json 匹配当前技能的高频题，
  仅作为出题提示，不原样照抄。
"""

import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KNOWLEDGE_DIR = ROOT / "docs" / "knowledge"
QUESTION_BANK_FILE = ROOT / "server" / "app" / "resources" / "interview_question_bank.json"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]*")
_STOP_CJK = {"如何", "什么", "怎么", "哪些", "一下", "请讲", "具体", "结合", "项目", "问题", "学生"}


def _tokens(text: str) -> set[str]:
    text = str(text or "")
    tokens: set[str] = set()
    for m in _LATIN_RE.findall(text):
        tok = m.lower()
        if len(tok) >= 2:
            tokens.add(tok)
    for seg in _CJK_RE.findall(text):
        if len(seg) <= 2:
            if seg not in _STOP_CJK:
                tokens.add(seg)
            continue
        for i in range(len(seg) - 1):
            bigram = seg[i:i + 2]
            if bigram not in _STOP_CJK:
                tokens.add(bigram)
    return tokens


@lru_cache(maxsize=1)
def _knowledge_chunks() -> tuple[dict, ...]:
    chunks: list[dict] = []
    if not KNOWLEDGE_DIR.exists():
        return tuple()
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        doc_title = path.stem
        section = ""
        buf: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# ") and not doc_title:
                doc_title = stripped[2:].strip()
            if stripped.startswith("# "):
                doc_title = stripped[2:].strip()
                continue
            if stripped.startswith("## "):
                if section and buf:
                    chunks.append({
                        "title": doc_title,
                        "section": section,
                        "text": " ".join(buf).strip()[:900],
                        "tokens": _tokens(f"{doc_title} {section} {' '.join(buf)}"),
                    })
                section = stripped[3:].strip()
                buf = []
                continue
            if not stripped or stripped.startswith("来源：") or stripped.startswith("更新日期："):
                continue
            buf.append(stripped)
        if section and buf:
            chunks.append({
                "title": doc_title,
                "section": section,
                "text": " ".join(buf).strip()[:900],
                "tokens": _tokens(f"{doc_title} {section} {' '.join(buf)}"),
            })
    return tuple(chunks)


def retrieve_knowledge(query: str, top_k: int = 4) -> list[dict]:
    """按关键词重叠度检索知识库片段（返回 title/section/text/score）。"""
    q_tokens = _tokens(query)
    if not q_tokens:
        return []
    scored: list[tuple[int, int, dict]] = []
    for chunk in _knowledge_chunks():
        overlap = len(q_tokens & chunk["tokens"])
        if overlap <= 0:
            continue
        # 同分时优先《技术面试准备指南》等通用求职资料，再按原文顺序
        bonus = 1 if "面试" in chunk["title"] or "简历" in chunk["title"] else 0
        scored.append((overlap + bonus, overlap, chunk))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for _score, _overlap, chunk in scored:
        key = (chunk["title"], chunk["section"])
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "title": chunk["title"],
            "section": chunk["section"],
            "text": chunk["text"],
        })
        if len(out) >= top_k:
            break
    return out


@lru_cache(maxsize=1)
def _question_bank() -> tuple[dict, ...]:
    if not QUESTION_BANK_FILE.exists():
        return tuple()
    try:
        data = json.loads(QUESTION_BANK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return tuple()
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return tuple()
    return tuple(it for it in items if isinstance(it, dict) and it.get("questions"))


def _alias_matches(alias: str, text: str) -> bool:
    a = str(alias or "").strip().lower()
    if not a:
        return False
    if re.fullmatch(r"[a-z0-9+#./ -]+", a):
        return re.search(rf"(?<![a-z0-9+#]){re.escape(a)}(?![a-z0-9+#])", text) is not None
    return a in text


def suggest_questions(hints: list[str], asked: list[str] | None = None, limit: int = 3) -> list[dict]:
    """按技能/主题提示匹配题库高频题，过滤已问过的题干。"""
    hint_text = " ".join(str(h) for h in (hints or []) if h).lower()
    if not hint_text:
        return []
    asked_set = {str(q).strip() for q in (asked or []) if str(q).strip()}
    out: list[dict] = []
    for item in _question_bank():
        skill = str(item.get("skill") or "")
        aliases = [skill] + [str(a) for a in (item.get("aliases") or [])]
        if not any(_alias_matches(a, hint_text) for a in aliases):
            continue
        for question in item.get("questions") or []:
            text = str(question).strip()
            if not text or text in asked_set:
                continue
            out.append({"skill": skill, "type": str(item.get("type") or "技术"), "question": text})
            if len(out) >= limit:
                return out
    return out
