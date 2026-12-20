# -*- coding: utf-8 -*-
"""长尾技能归一（SubTask 11.4）。

词典未命中技能的处理策略：
1. embedding 检索相似 JD 片段（VectorIndex.search_jd）；
2. 相似度 ≥ RAG_HIGH_THRESHOLD 且召回片段经 scan_fn 扫出词表技能
   → RAG 高置信直判（不调 LLM，证据为 job_id + JD 原文片段）；
3. 否则调 LLM 判断（低置信兜底），LLM 只允许在召回候选中归一，不得凭空造技能。

由匹配引擎（SubTask 5.1）调用；scan_fn 由匹配引擎提供（词典正则扫描）。
"""

from server.app.core.llm import chat_json
from server.app.models.longtail import LongTailJudgement
from server.app.rag.embedder import embed_texts
from server.app.rag.retriever import VectorIndex

RAG_HIGH_THRESHOLD = 0.85
NORMALIZE_RULE = (
    "判断口径：若该术语是候选技能的明确子模块、常见拼写/版本写法或生态别名"
    "（如 SpringMVC/SpringData 属 Spring，Vue2/Vue3 属 Vue，reactjs 属 React），应归入该候选；"
    "若只是相邻或相关技术、宽泛概念，则判无等价。"
)
JUDGE_SYSTEM = (
    "你是技能术语专家。给定一个简历/JD 中出现的技能术语、若干召回的 JD 语境片段和候选词表技能列表，"
    "判断该术语是否等价于候选中的某一项。" + NORMALIZE_RULE +
    "必须严格输出 JSON：等价技能(字符串，只能是候选列表中的技能名，"
    "无等价则为空字符串)、理由(字符串，引用片段原文)。不得输出候选之外的技能名。"
)
BASELINE_JUDGE_SYSTEM = (
    "你是技能术语专家。给定一个简历/JD 中出现的技能术语和候选词表技能列表，"
    "判断该术语是否等价于候选中的某一项。" + NORMALIZE_RULE +
    "必须严格输出 JSON：等价技能(字符串，只能是候选列表中的技能名，"
    "无等价则为空字符串)、理由(字符串，说明判断依据)。不得输出候选之外的技能名。"
)


def _lexicon_candidates(term: str, matcher, top_k: int = 10) -> list[str]:
    """消融基线用：不经 RAG 召回，按字符串相似度从词表取候选。

    候选噪声修复（M10-T5）：
    1. 子串匹配（候选名 ⊆ 术语 或 术语 ⊆ 候选名）优先保留——覆盖
       JS→JavaScript、LinuxC→Linux、SpringMVC→Spring 这类应归一正例；
    2. difflib 模糊候选加 ratio≥0.6 过滤——SKU 对 Spark/Flask 的 ratio≈0.5，
       旧版会把这些不相关项混进候选，导致负例"看似有候选可选"；
    3. 仍不足 top_k 时宁缺毋滥，返回实际通过过滤的数量。
    """
    import difflib

    names = list(matcher.patterns.keys())
    lower_term = term.lower()
    contains: list[str] = []
    fuzzy: list[str] = []
    for n in names:
        n_lower = n.lower()
        if (n_lower in lower_term or lower_term in n_lower) and n_lower != lower_term:
            contains.append(n)
        elif n_lower != lower_term:
            ratio = difflib.SequenceMatcher(None, lower_term, n_lower).ratio()
            if ratio >= 0.6:
                fuzzy.append((ratio, n))
    fuzzy.sort(key=lambda t: -t[0])
    fuzzy_names = [n for _, n in fuzzy]
    return list(dict.fromkeys(contains + fuzzy_names))[:top_k]


def resolve_longtail_baseline(term: str, matcher) -> dict:
    """消融基线（纯词典 + LLM 兜底）：不做 RAG 召回，直接以字符串相似候选交 LLM 判断。

    返回结构与 resolve_longtail 一致；embedding_cost 恒为 0，无 evidence。
    """
    result = {"term": term, "normalized": None, "similarity": None, "evidence": [], "embedding_cost": 0.0}
    candidates = _lexicon_candidates(term, matcher)
    if not candidates:
        result["method"] = "unresolved"
        return result
    prompt = (
        f"待判断技能术语：{term}\n\n候选词表技能：{'、'.join(candidates)}\n\n"
        "请判断该术语是否等价于某个候选技能。"
    )
    parsed, meta = chat_json(prompt, LongTailJudgement, system=BASELINE_JUDGE_SYSTEM, cache=True, allow_local=True)
    result["llm_meta"] = meta
    normalized = parsed.等价技能.strip()
    if normalized in candidates:
        result["method"] = "llm"
        result["normalized"] = normalized
        result["llm_reason"] = parsed.理由
    else:
        result["method"] = "unresolved"
    return result


def resolve_longtail(term: str, scan_fn, top_k: int = 5) -> dict:
    """归一长尾技能术语。

    参数：
        term: 未命中词典的技能术语（如"LangChain"）
        scan_fn: Callable[[str], list[str]]，对 JD 片段文本扫描词表技能，返回命中的技能名
        top_k: 召回片段数

    返回：
        {term, method: 'rag_high'|'llm'|'unresolved', normalized, similarity, evidence}
        evidence 每条含 job_id / job_code / 职位名称 / 片段原文 / 相似度，可回溯到岗位画像。
    """
    index = VectorIndex.instance()
    vectors, embed_meta = embed_texts([term])
    query_vector = vectors[0]
    hits = index.search_jd(term, top_k=top_k, query_vector=query_vector)
    evidence = [
        {
            "job_id": h["job_id"],
            "job_code": h["job_code"],
            "职位名称": h["职位名称"],
            "片段原文": h["片段原文"],
            "相似度": h["相似度"],
        }
        for h in hits
    ]
    result = {
        "term": term,
        "normalized": None,
        "similarity": hits[0]["相似度"] if hits else 0.0,
        "evidence": evidence,
        "embedding_cost": embed_meta.get("cost", 0.0),
    }

    # RAG 高置信直判
    if hits and hits[0]["相似度"] >= RAG_HIGH_THRESHOLD:
        for hit in hits:
            candidates = scan_fn(hit["片段原文"])
            if candidates:
                result["method"] = "rag_high"
                result["normalized"] = candidates[0]
                return result

    # LLM 低置信兜底：候选 = 召回片段中扫出的全部词表技能
    candidates: list[str] = []
    for hit in hits:
        for name in scan_fn(hit["片段原文"]):
            if name not in candidates:
                candidates.append(name)
    if not candidates:
        result["method"] = "unresolved"
        return result

    context = "\n\n".join(
        f"【片段{i + 1}】（{h['职位名称']}，相似度 {h['相似度']}）：{h['片段原文'][:300]}"
        for i, h in enumerate(hits)
    )
    prompt = (
        f"待判断技能术语：{term}\n\n候选词表技能：{'、'.join(candidates)}\n\n"
        f"JD 语境片段：\n{context}\n\n请判断该术语是否等价于某个候选技能。"
    )
    parsed, meta = chat_json(prompt, LongTailJudgement, system=JUDGE_SYSTEM, cache=True, allow_local=True)
    result["llm_meta"] = meta
    normalized = parsed.等价技能.strip()
    if normalized in candidates:
        result["method"] = "llm"
        result["normalized"] = normalized
        result["llm_reason"] = parsed.理由
    else:
        result["method"] = "unresolved"
    return result
