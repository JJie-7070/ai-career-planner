# -*- coding: utf-8 -*-
"""JD 技能候选提取器（M10-T1：生成改选择）。

设计目标：给"选择式学生"提供选择菜单——学生不再自由生成技能名，而是从候选池中选择，
幻觉被结构性消除（候选池之外的名字选不出来）。

候选池三个来源（全部可回溯 JD 原文）：
1. lexicon：skill_lexicon 正则扫描命中的词表规范名（复用 LexiconMatcher.scan，重叠取最长）；
2. latin：拉丁技术 token（Java / Spring Boot / Vue3），相邻拉丁词合并；
3. spans：锚定窗口短语——"精通/熟悉/掌握/具备/负责…"后续片段按分隔符切开，
   覆盖教师画像中"归纳改写型"技能名所需的原文素材（如"收集市场信息"→素材"市场信息"）。

召回口径（eval_candidate_recall.py）：
- 严格召回：教师技能名与某候选规范化后互为子串（教师复合名 ⊇ 候选素材）；
- 覆盖召回：教师技能名对候选池的字符 bigram 覆盖率 ≥ 0.8（素材足以组装该技能名）。
"""

import re
from functools import lru_cache

from server.app.core.lexicon import get_matcher

# 锚定动词：JD 中技能表述的高频引导词
ANCHORS = [
    "精通", "熟练掌握", "熟练使用", "熟练运用", "熟练", "熟悉", "掌握", "了解",
    "具备", "负责", "能够", "会用", "会使用", "使用", "运用", "需要", "要求",
]
CERT_ANCHORS = ["证书", "资格证", "认证", "持证", "职称"]

# 窗口结束符：句子边界
WINDOW_STOP = re.compile(r"[。！？!?\n；;]")
WINDOW_MAX_CHARS = 30
# 窗口内部分隔符：切出短语级素材
SPAN_SPLIT = re.compile(r"[、，,：:；;。和与及或/＋]")
# 拉丁 token（允许相邻词以单空格连接：Spring Boot）
LATIN_SPAN = re.compile(r"[A-Za-z][A-Za-z0-9+#._/\-]*(?: [A-Za-z][A-Za-z0-9+#._/\-]*)?")
MIN_SPAN_LEN = 2
MAX_SPAN_LEN = 16


def norm_key(s: str) -> str:
    """规范化：去空白/标点、小写，保留字母数字与 CJK，用于匹配口径统一。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", str(s).lower())


# prompt 模板字段拆分：候选挖掘只作用于职位描述正文，避免元数据字段污染菜单
DESC_MARK = "岗位描述："


def split_jd_prompt(prompt: str) -> tuple[str, str]:
    """从模板化 prompt（岗位名称/工作地址/…/岗位描述）拆出 (岗位名称, 描述正文)。

    非模板文本（无"岗位描述："标记）原样返回，岗位名称取首行。
    """
    text = prompt or ""
    if DESC_MARK in text:
        head, _, desc = text.partition(DESC_MARK)
        title = ""
        for line in head.splitlines():
            if line.startswith("岗位名称："):
                title = line[len("岗位名称："):].strip()
                break
        return title, desc.strip()
    lines = text.splitlines()
    title = lines[0].strip() if lines else ""
    return title, text


def _bigrams(s: str) -> list[str]:
    """CJK 字符 bigram + 拉丁整词，作为覆盖度度量的最小词元。"""
    tokens: list[str] = []
    for m in re.finditer(r"[a-z0-9+#./]+|[\u4e00-\u9fff]", s):
        tok = m.group(0)
        if re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            if len(tok) == 1:
                tokens.append(tok)
            else:
                tokens.extend(tok[i : i + 2] for i in range(len(tok) - 1))
        else:
            tokens.append(tok)
    return tokens


def bigram_coverage(name: str, text: str) -> float:
    """name 的词元在 text（规范化后）中的覆盖率；空名返回 0。"""
    grams = _bigrams(norm_key(name))
    if not grams:
        return 0.0
    hay = norm_key(text)
    return sum(1 for g in grams if g in hay) / len(grams)


def _clause_spans(text: str) -> list[str]:
    """全 JD 分句短语：按标点/编号切分，保留 2-16 字片段。

    覆盖"1. xxx 2. xxx"式职责列表——中文 JD 技能表述的主要载体，锚定动词
    覆盖不到的部分由这里兜底。
    """
    frags: list[str] = []
    for chunk in re.split(r"[。！？!?\n；;，,、：:（）()【】\[\] ]+", text):
        chunk = re.sub(r"^[0-9]{1,2}[.、)．]\s*|^[•·▪○a-zA-Z][.、)]\s*", "", chunk.strip())
        if MIN_SPAN_LEN <= len(chunk) <= MAX_SPAN_LEN:
            frags.append(chunk)
    return frags


def _window_fragments(text: str, anchors: list[str]) -> list[str]:
    """锚定动词后的窗口短语素材。"""
    frags: list[str] = []
    for anchor in anchors:
        start = 0
        while True:
            idx = text.find(anchor, start)
            if idx < 0:
                break
            begin = idx + len(anchor)
            stop_m = WINDOW_STOP.search(text, begin)
            end = min(stop_m.start() if stop_m else len(text), begin + WINDOW_MAX_CHARS)
            for frag in SPAN_SPLIT.split(text[begin:end]):
                frag = frag.strip(" \t：:（）()\-—~~")
                if MIN_SPAN_LEN <= len(frag) <= MAX_SPAN_LEN:
                    frags.append(frag)
            start = idx + len(anchor)
    return frags


def _latin_spans(text: str) -> list[str]:
    return [m.group(0).strip() for m in LATIN_SPAN.finditer(text)]


def extract_candidates(jd_text: str) -> dict:
    """从 JD 原文提取技能候选池与证书候选。

    返回 {lexicon, spans, certs}；lexicon 为词表规范名，spans 为 JD 原文短语
    （含拉丁 token 与锚定窗口素材），certs 为证书相关候选。
    """
    matcher = get_matcher()
    text = jd_text or ""
    lexicon = matcher.scan(text)
    window = _window_fragments(text, ANCHORS)
    spans: list[str] = []
    seen: set[str] = set()
    for cand in _clause_spans(text) + _latin_spans(text) + window:
        key = norm_key(cand)
        if key and key not in seen:
            seen.add(key)
            spans.append(cand)
    certs: list[str] = []
    seen_cert: set[str] = set()
    for frag in _window_fragments(text, CERT_ANCHORS):
        key = norm_key(frag)
        if key and key not in seen_cert:
            seen_cert.add(key)
            certs.append(frag)
    return {"lexicon": lexicon, "spans": spans, "certs": certs, "_window": window}


def skill_recalled(skill_name: str, candidates: list[str], *, coverage_threshold: float = 0.8) -> dict:
    """教师技能名是否被候选池召回。

    strict：与某候选互为子串（规范化后）；
    covered：对候选池整体（含合并文本）bigram 覆盖率 ≥ 阈值。
    """
    name_key = norm_key(skill_name)
    if not name_key:
        return {"strict": False, "covered": False, "coverage": 0.0}
    pool_keys = [norm_key(c) for c in candidates if norm_key(c)]
    strict = any(
        (name_key in k or k in name_key) and min(len(name_key), len(k)) >= MIN_SPAN_LEN
        for k in pool_keys
    )
    pool_text = "".join(pool_keys)
    coverage = bigram_coverage(skill_name, pool_text)
    return {"strict": strict, "covered": coverage >= coverage_threshold, "coverage": round(coverage, 3)}


@lru_cache(maxsize=1)
def get_candidates_ref() -> list[str]:
    """词表全部规范名（供菜单补齐等场景）。"""
    return list(get_matcher().patterns.keys())


def compress_menu(cands: dict, top_k: int = 20) -> list[str]:
    """候选菜单压缩（T1/T2 迭代）：全池 → top_k 条，降低学生选择难度。

    排序策略（与技能表述的可信度对齐）：
    0. 词典命中（词表规范名，最高可信）——全部保留；
    1. 拉丁技术 token（Java / Spring Boot，技能名主体）；
    2. 锚定窗口短语（"精通/熟悉…"引导，明确技能表述）；
    3. 普通分句短语（兜底素材）。
    每类内部保持 JD 出现顺序；词典类全保留，其余类按名额依次填充。

    注意：仅构造训练数据与推理菜单时使用；extract_candidates 全池口径
    保持不变（T1 召回验收记录基于全池）。
    """
    lexicon = list(cands.get("lexicon", []))
    spans = list(cands.get("spans", []))
    latin = [s for s in spans if LATIN_SPAN.fullmatch(s.strip())]
    window = [s for s in spans if s in set(_window_fragments_cache_get(cands))]
    clause = [s for s in spans if s not in set(latin) | set(window)]
    menu: list[str] = []
    seen: set[str] = set()
    for group in (lexicon, latin, window, clause):
        for item in group:
            key = norm_key(item)
            if key and key not in seen:
                seen.add(key)
                menu.append(item)
        if len(menu) >= top_k:
            break
    return menu[:top_k]


def _window_fragments_cache_get(cands: dict) -> list[str]:
    """从已提取结果还原窗口短语集合（避免对 JD 重复跑锚定扫描）。"""
    return cands.get("_window", [])
