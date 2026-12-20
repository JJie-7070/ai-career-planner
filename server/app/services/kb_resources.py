# -*- coding: utf-8 -*-
"""成长资源包服务（扩展迭代一期A）。

双层确定性候选 + LLM 理由回填（选择式口径，复用 M10 方法论）：
- 层 1 方向桶：缺失/命中技能 → 方向（后端/前端/算法数据/测试运维）→ KB 方向文档
  加画像缺口回落（无实习→07、缺证书→06、项目少→08）与通用兜底（01/10）
- 层 2 检索聚合：search_kb chunk 按 source_file 聚合（得分取 max）→ 文档级候选
- 两层合并去重，上限 5；LLM 只补推荐理由，菜单外文档剔除留痕

全部确定性逻辑可单测；kb_chunks 无嵌入时候选为空（completeness 不误报）。
"""

import re

from server.app.core.db import ensure_rag_tables, get_conn
from server.app.models.report import GrowthResourcePack, ResourceItem
from server.app.rag.embedder import embed_texts
from server.app.rag.retriever import VectorIndex

SNIPPET_MAX = 120  # 资源摘录截断长度（短于引用摘录，突出文档名与理由）
MAX_RECOMMEND = 5
MIN_RECOMMEND = 2  # 通用兜底补充到的最小条数

_KB_META_LINE = re.compile(r"^(#{1,6}\s|来源[：:]|更新日期[：:]|$)")


def clean_kb_snippet(text: str, limit: int = SNIPPET_MAX) -> str:
    """清洗 KB 切片摘录：剥离 markdown 标题行与 来源/更新日期 元信息行，只留正文。"""
    body_lines = [ln.strip() for ln in (text or "").splitlines() if not _KB_META_LINE.match(ln.strip())]
    body = " ".join(ln for ln in body_lines if ln)
    return body[:limit]

# 方向桶 → KB 文档前缀号 + 技能关键词（小写子串匹配，锚定 skill_lexicon 词表技能名）
DIRECTION_BUCKETS: dict[str, dict] = {
    "后端开发": {
        "doc_prefix": "03",
        "keywords": (
            "java", "spring", "mybatis", "maven", "servlet", "jdbc", "mysql",
            "redis", "mongodb", "rabbitmq", "kafka", "dubbo", "微服务", "api",
            "nginx", "tomcat", "netty", "分布式", "缓存", "消息队列",
        ),
    },
    "前端开发": {
        "doc_prefix": "02",
        "keywords": (
            "vue", "react", "javascript", "typescript", "html", "css", "jquery",
            "webpack", "vite", "node", "element", "echarts", "小程序", "es6", "前端",
        ),
    },
    "算法与数据": {
        "doc_prefix": "04",
        "keywords": (
            "python", "机器学习", "深度学习", "tensorflow", "pytorch",
            "pandas", "numpy", "hadoop", "spark", "hive", "flink", "数据仓库",
            "数据挖掘", "数据分析", "nlp", "opencv", "算法", "大模型", "llm",
        ),
        "exact": ("sql",),  # 短名易子串误命中（MySQL/NoSQL），按整名精确匹配
    },
    "测试与运维": {
        "doc_prefix": "05",
        "keywords": (
            "测试", "selenium", "jmeter", "postman", "pytest", "自动化", "性能测试",
            "linux", "shell", "运维", "docker", "kubernetes", "k8s", "jenkins",
            "git", "持续集成", "监控",
        ),
    },
}

# 画像缺口回落 / 通用兜底文档前缀号
DOC_FALLBACK_NO_INTERN = "07"     # 无实习经历 → 实习策略与求职时间线
DOC_FALLBACK_NO_CERT = "06"       # 证书清单为空 → 证书与竞赛价值分析
DOC_FALLBACK_WEAK_PROJECT = "08"  # 项目经历少于 2 项 → 项目经历与简历撰写方法
DOC_GENERIC_TREND = "01"          # 行业趋势（兜底）
DOC_GENERIC_METHOD = "10"         # 职业规划方法论（兜底）

# KB 文档前缀号 → 方向标签（前端展示用）
_PREFIX_DIRECTION = {v["doc_prefix"]: k for k, v in DIRECTION_BUCKETS.items()}

# 前缀号 → 展示名兜底（kb_chunks 有嵌入时以实际 source_file 解析为准）
DOC_NAMES: dict[str, str] = {
    "01": "计算机行业趋势与岗位结构",
    "02": "前端开发方向能力要求与成长路径",
    "03": "后端开发方向能力要求与成长路径",
    "04": "算法与数据方向能力要求与成长路径",
    "05": "测试与运维方向能力要求与成长路径",
    "06": "证书与竞赛价值分析",
    "07": "实习策略与求职时间线",
    "08": "项目经历与简历撰写方法",
    "09": "技术面试准备指南",
    "10": "职业规划方法论与动态调整",
}


def kb_prefix(source_file: str) -> str:
    """从 source_file（docs/knowledge/02-xxx.md）提取前缀号。"""
    m = re.search(r"(\d{2})-[^/]*\.md$", source_file or "")
    return m.group(1) if m else ""


def kb_prefix_display(source_file: str) -> str:
    """source_file → 展示名（去路径、去序号、去扩展名）。"""
    name = (source_file or "").rsplit("/", 1)[-1]
    name = re.sub(r"^\d{2}-", "", name)
    return re.sub(r"\.md$", "", name)


def map_directions(skills: list[str]) -> dict[str, list[str]]:
    """技能名 → 方向桶（关键词子串匹配 + 短名整名精确匹配），返回 {方向: [命中的技能]}，保序去重。"""
    hit: dict[str, list[str]] = {}
    for skill in skills or []:
        low = (skill or "").lower()
        if not low:
            continue
        for direction, cfg in DIRECTION_BUCKETS.items():
            matched = any(kw in low for kw in cfg["keywords"]) or low in cfg.get("exact", ())
            if matched:
                lst = hit.setdefault(direction, [])
                if skill not in lst:
                    lst.append(skill)
    return hit


def fallback_docs(profile: dict) -> list[tuple[str, str]]:
    """画像缺口回落文档：[(前缀号, 锚定短板)]，确定性规则。"""
    out: list[tuple[str, str]] = []
    if not (profile.get("实习经历") or []):
        out.append((DOC_FALLBACK_NO_INTERN, "暂无实习经历"))
    if not (profile.get("证书清单") or []):
        out.append((DOC_FALLBACK_NO_CERT, "暂无证书积累"))
    if len(profile.get("项目经历") or []) < 2:
        out.append((DOC_FALLBACK_WEAK_PROJECT, "项目经历数量偏少"))
    return out


def build_resource_candidates(match: dict, profile: dict, job_name: str = "") -> GrowthResourcePack:
    """确定性构建资源包候选（方向桶 + 画像回落 + 检索聚合，合并去重，≤5）。

    不调 LLM；kb_chunks 无嵌入或无技能信号时返回空 pack（候选数=0，
    completeness 不误报）。推荐项的 文档 字段为 KB 前缀号（如 '03'），
    前端/导出据此映射展示名。
    """
    skill = match.get("技能匹配", {})
    missing = list(skill.get("missing_skills") or [])
    matched = list(skill.get("matched_skills") or [])
    profile_gaps = fallback_docs(profile)
    if not missing and not matched and not profile_gaps and not job_name:
        return GrowthResourcePack()

    # —— 层 1a：方向桶（缺失技能优先锚定，命中技能作巩固补充，排后） ——
    prefix_anchors: dict[str, list[str]] = {}
    order: list[str] = []
    for direction, skills_hit in map_directions(missing).items():
        prefix = DIRECTION_BUCKETS[direction]["doc_prefix"]
        if prefix not in order:
            prefix_anchors.setdefault(prefix, [])
            order.append(prefix)
        prefix_anchors[prefix].extend(skills_hit)
    for direction, skills_hit in map_directions(matched).items():
        prefix = DIRECTION_BUCKETS[direction]["doc_prefix"]
        if prefix not in order:
            prefix_anchors.setdefault(prefix, [])
            order.append(prefix)
        prefix_anchors[prefix].extend(f"巩固 {s}" for s in skills_hit)

    # —— 层 1b：画像缺口回落 ——
    for prefix, gap in profile_gaps:
        if prefix not in order:
            prefix_anchors.setdefault(prefix, [])
            order.append(prefix)
        prefix_anchors[prefix].append(gap)

    # —— 层 1c：无技能缺口时按目标岗位方向兜底（避免资源包为空） ——
    if not order and job_name:
        for direction in map_directions([job_name]):
            prefix = DIRECTION_BUCKETS[direction]["doc_prefix"]
            if prefix not in order:
                order.append(prefix)
                prefix_anchors.setdefault(prefix, [f"目标岗位：{job_name}"])
        if not order:
            order.append(DOC_GENERIC_TREND)
            prefix_anchors.setdefault(DOC_GENERIC_TREND, [f"目标岗位通用成长参考：{job_name}"])

    if not order:
        return GrowthResourcePack()

    # —— 层 2：检索聚合（kb_chunks 有嵌入时；chunk 按 source_file 聚合得分取 max） ——
    conn = get_conn()
    try:
        ensure_rag_tables(conn)
        kb_count = conn.execute(
            "SELECT COUNT(*) FROM kb_chunks WHERE embedding IS NOT NULL"
        ).fetchone()[0]
        # 前缀号 → 实际展示名（优先库内 source_file，兜底静态表）
        name_map: dict[str, str] = dict(DOC_NAMES)
        for row in conn.execute("SELECT DISTINCT source_file FROM kb_chunks").fetchall():
            prefix = kb_prefix(row["source_file"])
            if prefix:
                name_map[prefix] = kb_prefix_display(row["source_file"])
    finally:
        conn.close()

    prefix_best: dict[str, tuple[float, str]] = {}  # 前缀号 → (相似度, top 摘录)
    if kb_count > 0:
        query_parts = [job_name] + missing[:6] + ["学习路径", "能力要求", "成长"]
        query = " ".join(p for p in query_parts if p)
        vectors, _ = embed_texts([query])
        hits = VectorIndex.instance().search_kb(query, top_k=12, query_vector=vectors[0])
        for h in hits:
            prefix = kb_prefix(h["source_file"])
            sim = float(h.get("相似度", 0.0))
            if prefix and (prefix not in prefix_best or sim > prefix_best[prefix][0]):
                prefix_best[prefix] = (sim, clean_kb_snippet(h.get("片段原文") or ""))

    # —— 合并：层 1 候选优先；检索补充仅接受与目标岗位/已有锚定方向一致的文档 ——
    job_prefixes = {
        DIRECTION_BUCKETS[d]["doc_prefix"] for d in map_directions([job_name])
    } if job_name else set()
    allowed_prefixes = {p for p in order if p in _PREFIX_DIRECTION} | job_prefixes
    for prefix in prefix_best:
        if len(order) >= MIN_RECOMMEND:
            break
        if prefix in order or prefix not in allowed_prefixes:
            continue
        direction = _PREFIX_DIRECTION.get(prefix, "")
        prefix_anchors[prefix] = [f"目标岗位方向：{job_name or direction}"]
        order.append(prefix)

    pack = GrowthResourcePack(候选数=len(order))
    for prefix in order[:MAX_RECOMMEND]:
        sim, snippet = prefix_best.get(prefix, (0.0, ""))
        pack.推荐.append(
            ResourceItem(
                文档=prefix,
                文档名=name_map.get(prefix, prefix),
                方向=_PREFIX_DIRECTION.get(prefix, "通用"),
                锚定短板=list(dict.fromkeys(prefix_anchors[prefix]))[:4],
                摘录=snippet,
                相似度=sim,
            )
        )

    # —— 通用兜底：候选不足 MIN_RECOMMEND 时补 01/10（明确用途，避免“检索补充”泛化推荐） ——
    for prefix, anchor in ((DOC_GENERIC_TREND, "行业趋势"), (DOC_GENERIC_METHOD, "规划复盘")):
        if len(pack.推荐) >= MIN_RECOMMEND:
            break
        if prefix not in [r.文档 for r in pack.推荐]:
            sim, snippet = prefix_best.get(prefix, (0.0, ""))
            pack.推荐.append(
                ResourceItem(
                    文档=prefix,
                    文档名=name_map.get(prefix, prefix),
                    方向="通用",
                    锚定短板=[anchor],
                    摘录=snippet,
                    相似度=sim,
                )
            )
    pack.候选数 = len(pack.推荐)
    return pack


_GENERIC_REASONS = {
    DOC_GENERIC_TREND: "用于了解目标方向的行业趋势与岗位结构，辅助校准求职节奏与目标选择。",
    DOC_GENERIC_METHOD: "用于按评估周期复盘目标与行动，出现偏差时动态调整计划。",
}


def default_reason(item: ResourceItem) -> str:
    """LLM 理由缺省时的规则模板（锚定短板，不编造）。"""
    if item.文档 in _GENERIC_REASONS:
        return _GENERIC_REASONS[item.文档]
    if item.锚定短板:
        return f"针对「{'、'.join(item.锚定短板[:2])}」推荐学习该文档，补齐对应方向的能力要求与成长路径。"
    return "与目标岗位能力要求相关的通用成长参考。"


def merge_reasons(pack: GrowthResourcePack, draft_reasons: list) -> GrowthResourcePack:
    """LLM 理由回填：按文档（前缀号）匹配；菜单外剔除留痕；空理由用默认模板。

    draft_reasons：list[ResourceReason]（Pydantic 模型或同构 dict）。
    """
    if not pack.推荐:
        return pack
    menu = {r.文档 for r in pack.推荐}
    reasons: dict[str, str] = {}
    for rr in draft_reasons or []:
        doc = (str(getattr(rr, "文档", "") or "")).strip()
        reason = str(getattr(rr, "推荐理由", "") or "").strip()
        if doc in menu:
            if reason and doc not in reasons:
                reasons[doc] = reason
        else:
            pack.过滤留痕.append(f"LLM 返回菜单外文档「{doc}」已剔除")
    for item in pack.推荐:
        item.推荐理由 = reasons.get(item.文档, "") or default_reason(item)
    return pack
