# -*- coding: utf-8 -*-
"""简历优化建议服务（扩展迭代三期 3.1）。

差距项确定性组装（可单测）+ LLM 改写建议（非思考模式 + 幂等缓存，同步返回）
+ KB 08 方法论检索注入。匹配结果优先取 match_results 最新 single/compare 记录，
无记录时实时 run_match（不落库，保持 match_results 口径纯净）。
"""

import json

from server.app.core.db import ensure_rag_tables, get_conn
from server.app.core.llm import chat_json
from server.app.models.advice import GapItem, ResumeAdvice
from server.app.rag.embedder import embed_texts
from server.app.rag.retriever import VectorIndex
from server.app.services.match_store import get_latest_match
from server.app.services.matching import run_match

SNIPPET_MAX = 200

KB_DOC_HINTS = {
    "missing": "岗位要求的以下技能尚未在简历中体现：{skills}。",
    "project": "项目经历数量偏少（{count} 个），建议补充或深挖已有项目的量化成果。",
    "cert": "简历未体现任何证书，可结合目标岗位要求补齐（语言/软考/竞赛等）。",
    "intern": "简历未体现实习经历，建议突出校园项目与可迁移能力。",
}


def build_gap_items(match: dict, profile: dict) -> list[GapItem]:
    """确定性差距项：缺失技能 + 项目数 + 证书 + 实习，逐项附依据。"""
    skill = match.get("技能匹配", {})
    items: list[GapItem] = []
    for s in skill.get("missing_skills") or []:
        items.append(GapItem(
            类型="缺失技能", 内容=s,
            依据=f"岗位要求该技能，学生画像未体现（命中 {len(skill.get('matched_skills') or [])}"
                 f"/{len(skill.get('required_skills') or [])}）",
        ))
    projects = profile.get("项目经历") or []
    if len(projects) < 2:
        items.append(GapItem(
            类型="项目经历", 内容=f"项目经历仅 {len(projects)} 个",
            依据="同类岗位通常要求 2 个以上可验证的项目经历",
        ))
    if not (profile.get("证书清单") or []):
        items.append(GapItem(类型="证书", 内容="暂无证书", 依据="证书是简历筛选的硬信号"))
    if not (profile.get("实习经历") or []):
        items.append(GapItem(类型="实习", 内容="暂无实习经历", 依据="实习经历是应届生简历的核心竞争力项"))
    return items


def _collect_kb_context(match: dict) -> tuple[str, list[str]]:
    """KB 08（项目经历与简历撰写方法）检索注入：返回 (摘录拼接, 来源列表)。"""
    conn = get_conn()
    try:
        ensure_rag_tables(conn)
        kb_count = conn.execute(
            "SELECT COUNT(*) FROM kb_chunks WHERE embedding IS NOT NULL"
        ).fetchone()[0]
    finally:
        conn.close()
    if kb_count == 0:
        return "", []
    query = "简历撰写 项目经历 量化 成长方法"
    vectors, _ = embed_texts([query])
    hits = VectorIndex.instance().search_kb(query, top_k=3, query_vector=vectors[0])
    snippets, sources, seen = [], [], set()
    for h in hits:
        source = h["source_file"].rsplit("/", 1)[-1]
        if source in seen:
            continue  # 同一文档多个分块命中时引用去重
        seen.add(source)
        snippets.append(f"《{source}》{h.get('片段原文', '')[:SNIPPET_MAX]}")
        sources.append(h["source_file"])
    return "\n".join(snippets), sources


def generate_resume_advice(student_id: int, job_code: str) -> dict:
    """生成简历优化建议：差距（最新匹配记录或实时匹配）→ LLM 改写建议（同步）。"""
    conn = get_conn()
    try:
        student_row = conn.execute(
            "SELECT name, profile_json FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        job_row = conn.execute(
            "SELECT 职位名称, 职位描述 FROM jobs WHERE 职位编码 = ?", (job_code,)
        ).fetchone()
    finally:
        conn.close()
    if student_row is None:
        raise ValueError(f"学生画像不存在：{student_id}")
    if job_row is None:
        raise ValueError(f"岗位不存在：{job_code}")

    profile = json.loads(student_row["profile_json"])
    latest = get_latest_match(student_id, job_code)
    match = latest["result"] if latest else run_match(student_id, job_code)

    gaps = build_gap_items(match, profile)
    kb_text, kb_sources = _collect_kb_context(match)

    schema = (
        '输出 JSON，schema：\n'
        '{"总评": str（60-120字，概括简历与目标岗位的核心差距与改进方向，不编造学生经历）,\n'
        ' "改写建议": [{"对象条目": str（针对的差距项或简历条目）,'
        ' "改写建议": str（2-3 句具体可操作，指向怎么改）,'
        ' "要点": [str]（改写时必须覆盖的关键词/量化数据）}]}'
        '（改写建议 3-6 条，覆盖全部差距项；不编造学生的项目或数据，量化建议给"如何获得该数据"的指引）'
    )
    prompt = (
        "## 输入数据\n"
        f"### 目标岗位\n{job_row['职位名称']}\n"
        f"### JD 摘要\n{(job_row['职位描述'] or '')[:600]}\n"
        f"### 匹配命中技能\n{json.dumps(match.get('技能匹配', {}).get('matched_skills', []), ensure_ascii=False)}\n"
        f"### 差距项（必须逐条覆盖）\n{json.dumps([g.model_dump() for g in gaps], ensure_ascii=False)}\n"
        f"### 学生简历关键条目\n"
        f"{json.dumps({k: profile.get(k, []) for k in ('专业技能', '项目经历', '实习经历', '证书清单')}, ensure_ascii=False)}\n"
        f"### 简历撰写方法参考（KB 08）\n{kb_text or '（无）'}\n\n"
        f"## 输出要求\n{schema}"
    )
    system = (
        "你是简历优化顾问，为大学生求职者给出针对目标岗位的简历改写建议。要求：\n"
        "1. 只依据输入数据，不编造学生经历、项目或数据；量化建议给获取路径。\n"
        "2. 建议具体可操作，指向简历的哪一条怎么改。\n"
        "3. 语言为简体中文，客观、有鼓励性。\n"
        "4. 只输出符合 schema 的 JSON 对象。"
    )
    # timeout=60：与前端 90s axios 超时对齐，避免单次网络挂起吃满重试预算
    advice, _ = chat_json(prompt, ResumeAdvice, system=system, temperature=0.2, thinking=False, cache=True, timeout=60.0)
    advice.引用资料 = kb_sources
    return {
        "gap_items": [g.model_dump() for g in gaps],
        "advice": advice.model_dump(),
        "match_summary": {
            "总分": match.get("总分"),
            "匹配等级": match.get("匹配等级"),
            "match_result_id": latest["id"] if latest else None,
        },
        "职位名称": job_row["职位名称"],
    }
