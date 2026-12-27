# -*- coding: utf-8 -*-
"""群体洞察服务（扩展迭代二期）：需求侧 / 供给侧 / 缺口分析 / 匹配矩阵。

- demand：job_skill_stats 预计算缓存 + 行业 SQL 聚合现算
- supply：students 全量画像聚合（matcher.match_name 归一口径）
- gap：需求 top-N vs 供给占比的确定性差值
- matrix：岗位池（仅已校准的方向代表岗，列收敛 ≤30）× 学生池预计算，
  run_match(allow_llm=False) 落 match_results(source='matrix', batch_id=时间戳)，读取按最新 batch_id

矩阵口径说明：allow_llm=False 跳过长尾归一，矩阵分数与手动匹配存在系统性小差，
前端需固定展示口径提示。
"""

import json
import re
from collections import Counter, defaultdict

from server.app.core.db import (
    ensure_job_skill_stats_table,
    ensure_match_results_table,
    get_conn,
)
from server.app.core.lexicon import get_matcher
from server.app.services.match_store import save_match_result
from server.app.services.matching import (
    DIM_ORDER,
    core_skill_groups_for_title,
    extract_student_skills,
    run_match,
)

MATRIX_INDUSTRY_LIMIT = 12  # 参与矩阵的代表行业数（按 JD 数取前 N 个行业）
MATRIX_LIMIT_STUDENTS = 50  # 矩阵默认最多学生数（ECharts heatmap 可控）

# 方向推荐面向计算机类学生：岗位池按「计算机相关行业 + 技术岗职位名」过滤，
# 避免销售/运营/法务/内容审核等非技术岗位因技能维度中性分较高而排到技术方向之前。
IT_INDUSTRY_KEYWORDS = (
    "计算机", "软件", "互联网", "IT服务", "信息技术", "人工智能", "大数据", "数据",
    "物联网", "电子", "半导体", "集成电路", "通信", "网络", "企业服务", "电子商务",
    "专业技术服务", "新媒体",
)
IT_TITLE_KEYWORDS = (
    "开发", "前端", "后端", "全栈", "Java", "Python", "C++", "C/C++", "C#", ".NET",
    "Vue", "React", "Node", "Go", "Rust", "PHP", "测试", "算法", "数据", "运维", "网络",
    "安全", "软件", "实施", "技术支持", "硬件", "嵌入式", "人工智能", "机器学习",
    "大数据", "云计算", "架构", "项目经理", "项目管理", "DBA", "游戏客户端", "游戏服务端",
)
NON_IT_TITLE_KEYWORDS = (
    "销售", "电话", "客服", "运营", "审核", "商务", "BD", "大客户", "律师", "法务",
    "行政", "人事", "财务", "会计", "主播", "市场", "策划", "推广", "营销", "渠道",
    "招商", "专员", "助理",
)
# 管理岗/非应届方向不进入方向推荐矩阵（避免“项目经理/主管”压过具体技术方向）
NON_ENTRY_TITLE_KEYWORDS = ("项目经理", "项目主管", "总监", "经理", "主管", "架构师", "负责人")
AI_JOB_KEYWORDS = (
    "人工智能", "机器学习", "深度学习", "大模型", "算法", "自然语言处理",
    "计算机视觉", "pytorch", "tensorflow", "python", "rag",
)
AI_JOB_EXCLUDE_KEYWORDS = (
    "材料", "化学", "物理", "能源", "电池", "催化", "生物", "医学", "药学",
    "离子", "器件", "盐差", "固态电解质",
)
# 方向推荐只保留面向计算机类学生的核心技术方向，避免技术支持/实施/质量管理等泛岗位压过主方向
MATRIX_CORE_TITLE_KEYWORDS = (
    "Java", "前端", "Vue", "React", "软件测试", "测试工程师", "测试开发",
    "C/C++", "C++", "算法", "人工智能", "大模型", "数据开发", "数据分析", "运维", "科研人员",
)
# 硬件测试岗识别：标题含“测试”且 JD 只有硬件测试信号、没有软件测试信号时，不进入方向池
HARDWARE_TEST_KEYWORDS = (
    "FPGA", "CPLD", "示波器", "万用表", "频谱仪", "信号源", "板卡", "仪器仪表",
    "硬件测试", "RS232", "RS422", "CAN/LVDS", "PCB", "电路板",
)
SOFTWARE_TEST_KEYWORDS = (
    "功能测试", "接口测试", "自动化测试", "性能测试", "测试用例", "软件测试",
    "Selenium", "Postman", "JMeter", "pytest", "缺陷",
)

# 公开渠道人工小样本补齐方向的标题与内容关键词（现有样本缺少独立算法/数据/运维标题）
AI_APP_TITLE_KEYWORDS = (
    "大模型应用", "大模型开发", "大模型工程", "大模型软件", "AI应用", "AI 应用",
    "AI全栈", "Agent", "智能体", "Harness", "Prompt",
)
ALGORITHM_TITLE_KEYWORDS = ("算法工程师", "算法研究员", "推荐算法", "搜索算法", "AIGC算法", "多模态算法", "算法")
ALGORITHM_EXCLUDE_TITLE_KEYWORDS = ("大模型应用", "Agent", "智能体", "Harness")
DATA_TITLE_KEYWORDS = ("数据开发", "大数据开发", "大数据研发", "数据工程师", "数据分析", "数仓", "数据仓库")
OPS_TITLE_KEYWORDS = ("运维", "SRE", "sre", "稳定性保障", "DevOps", "devops")
TESTDEV_TITLE_KEYWORDS = ("测试开发",)
TESTDEV_CONTENT_KEYWORDS = (
    "自动化测试", "测试框架", "测试平台", "接口测试", "性能测试", "测试用例",
    "质量保障", "CI/CD", "Jenkins", "pytest", "Selenium", "Appium",
)
SENIOR_TITLE_KEYWORDS = ("资深", "专家", "高级", "负责人", "架构师", "主管", "经理", "总监")
OPS_CONTENT_KEYWORDS = (
    "Linux", "Shell", "Docker", "Kubernetes", "K8S", "Nginx", "Jenkins",
    "Prometheus", "Grafana", "Zabbix", "运维", "监控", "部署", "CI/CD",
)
DATA_CONTENT_KEYWORDS = (
    "SQL", "Python", "Hive", "Spark", "Flink", "Hadoop", "Kafka", "ETL", "数据仓库", "数仓", "数据治理", "数据建模",
)
AI_APP_CONTENT_KEYWORDS = (
    "大模型", "LLM", "Agent", "智能体", "Prompt", "RAG", "LangChain", "Function Calling", "评测", "推理", "AI 应用",
)
ALGORITHM_CONTENT_KEYWORDS = (
    "机器学习", "深度学习", "PyTorch", "TensorFlow", "Transformer", "算法", "NLP", "自然语言处理", "推荐", "多模态", "计算机视觉",
)


def has_substantive_jd(jd: str, min_chars: int = 10) -> bool:
    """过滤空壳短 JD：去空白/零宽字符后有效长度不足视为无有效内容（与分块嵌入口径一致）。"""
    return len(re.sub(r"[\s\u200b\u2060\ufeff]+", "", jd or "")) >= min_chars


def is_it_job(title: str, industry: str) -> bool:
    """判断岗位是否属于面向计算机类学生的技术方向池。"""
    title = (title or "").strip()
    industry = (industry or "").strip()
    if not title or not industry:
        return False
    if any(k in title for k in NON_IT_TITLE_KEYWORDS):
        return False
    if not any(k in industry for k in IT_INDUSTRY_KEYWORDS):
        return False
    return any(k in title for k in IT_TITLE_KEYWORDS)


# ---------- 需求侧 ----------


def demand_insights() -> dict:
    """需求侧：行业分布（岗位数/薪资均值）+ 全库技能频次。"""
    conn = get_conn()
    try:
        ensure_job_skill_stats_table(conn)
        count = conn.execute("SELECT COUNT(*) FROM job_skill_stats").fetchone()[0]
        if count == 0:
            return {"built_at": None, "提示": "暂无需求数据，请先在数据准备中重建统计"}
        meta = conn.execute(
            "SELECT MAX(built_at) AS built_at FROM job_skill_stats"
        ).fetchone()
        industries = conn.execute(
            "SELECT 所属行业, COUNT(*) AS 岗位数, "
            "AVG((CAST(json_extract(salary_json, '$.max') AS REAL))) AS 薪资上限均值 "
            "FROM job_skill_stats WHERE 所属行业 != '' "
            "GROUP BY 所属行业 ORDER BY 岗位数 DESC LIMIT 20"
        ).fetchall()
        freq: Counter = Counter()
        for row in conn.execute("SELECT skill_freq_json FROM job_skill_stats").fetchall():
            freq.update(json.loads(row["skill_freq_json"]))
    finally:
        conn.close()
    return {
        "built_at": meta["built_at"] if meta else "",
        "岗位总数": count,
        "industries": [
            {"行业": r["所属行业"], "岗位数": r["岗位数"],
             "薪资上限均值": round(r["薪资上限均值"] or 0, 1)}
            for r in industries
        ],
        "skills": [{"技能": s, "频次": c} for s, c in freq.most_common(60)],
    }


# ---------- 供给侧 ----------


def supply_insights() -> dict:
    """供给侧：学生画像聚合（专业/学历/技能热度/维度强度/竞争力），全量现算。"""
    matcher = get_matcher()
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, profile_json, completeness, competitiveness FROM students"
        ).fetchall()
    finally:
        conn.close()

    majors: Counter = Counter()
    edu: Counter = Counter()
    skill_users: Counter = Counter()
    strength: Counter = Counter()
    compet = []
    for r in rows:
        try:
            profile = json.loads(r["profile_json"])
        except (ValueError, TypeError):
            continue
        majors[profile.get("专业") or "未填写"] += 1
        edu[profile.get("学历") or "未填写"] += 1
        if r["competitiveness"] is not None:
            compet.append(float(r["competitiveness"]))
        # 与匹配抽取同口径：扫描技能说明整条文本，并纳入项目/实习中的掌握证据
        matched_skills, _ = extract_student_skills(profile, matcher)
        for skill in matched_skills:
            skill_users[skill] += 1
        for dim, level in (profile.get("维度强度") or {}).items():
            if level in ("强", "中", "弱"):
                strength[f"{dim}·{level}"] += 1
    n = len(rows)
    return {
        "学生总数": n,
        "专业分布": [{"专业": k, "人数": v} for k, v in majors.most_common(15)],
        "学历分布": [{"学历": k, "人数": v} for k, v in edu.most_common()],
        "技能热度": [{"技能": s, "掌握人数": c} for s, c in skill_users.most_common(40)],
        "维度强度分布": [{"组合": k, "人数": v} for k, v in strength.most_common(20)],
        "竞争力均值": round(sum(compet) / len(compet), 1) if compet else None,
    }


# ---------- 缺口分析 ----------


def gap_insights(top_n: int = 15) -> dict:
    """缺口 = 需求占比 − 供给占比（同一词表口径），确定性排序。"""
    demand = demand_insights()
    supply = supply_insights()
    if demand.get("built_at") is None:
        return {"提示": demand.get("提示", "暂无需求数据"), "items": []}
    demand_total = demand["岗位总数"] or 1
    supply_total = supply["学生总数"] or 1
    demand_share = {s["技能"]: s["频次"] / demand_total for s in demand["skills"]}
    supply_share = {s["技能"]: s["掌握人数"] / supply_total for s in supply["技能热度"]}
    items = []
    for skill, d_share in demand_share.items():
        items.append({
            "技能": skill,
            "需求频次": round(d_share * demand_total),
            "需求占比": round(d_share, 4),
            "学生掌握数": round(supply_share.get(skill, 0) * supply_total),
            "供给占比": round(supply_share.get(skill, 0), 4),
            "缺口率": round(d_share - supply_share.get(skill, 0), 4),
        })
    items.sort(key=lambda x: -x["缺口率"])
    return {"items": items[:top_n]}


# ---------- 匹配矩阵 ----------


def _is_management_title(title: str) -> bool:
    title = (title or "").strip()
    if title in ("项目经理/主管",):
        return True
    return any(k in title for k in NON_ENTRY_TITLE_KEYWORDS)


def _is_hardware_test_job(title: str, jd: str) -> bool:
    """标题含“测试”且 JD 只有硬件测试信号、没有软件测试信号时判定为硬件测试岗。"""
    title = title or ""
    if "测试" not in title:
        return False
    low = (jd or "").lower()
    has_hw = any(k.lower() in low for k in HARDWARE_TEST_KEYWORDS)
    has_sw = any(k.lower() in low for k in SOFTWARE_TEST_KEYWORDS)
    return has_hw and not has_sw


def _pick_ai_algorithm_jobs(rows: list[dict], picked_codes: set[str], seen_titles: set[str]) -> list[dict]:
    """旧口径兜底：现有样本无独立 AI/算法标题时，从“科研人员”等岗位挑 1 个代表岗。"""
    scored: list[tuple[int, dict]] = []
    for r in rows:
        title = (r["职位名称"] or "").strip()
        jd = (r.get("职位描述") or "")
        if _is_management_title(title) or r["职位编码"] in picked_codes or title in seen_titles:
            continue
        if not any(k in title for k in ("科研", "算法", "人工智能", "数据", "大模型")):
            continue
        low = jd.lower()
        if any(k in jd for k in AI_JOB_EXCLUDE_KEYWORDS):
            continue
        score = sum(1 for k in AI_JOB_KEYWORDS if k in low)
        if score >= 2:
            scored.append((score, r))
    scored.sort(key=lambda x: (-x[0], x[1]["职位编码"]))
    picked = [r for _, r in scored[:1]]
    for r in picked:
        picked_codes.add(r["职位编码"])
        seen_titles.add((r["职位名称"] or "").strip())
    return picked


def _pick_direction_jobs(
    rows: list[dict],
    title_keywords: tuple[str, ...],
    content_keywords: tuple[str, ...],
    picked_codes: set[str],
    seen_titles: set[str],
    *,
    min_content: int = 2,
    exclude_title_keywords: tuple[str, ...] = (),
    penalize_research: bool = False,
    exclude_non_cs: bool = False,
) -> list[dict]:
    """按方向标题 + JD 内容选 1 个代表岗；优先非资深/非管理/非博士科研岗。"""
    scored: list[tuple[int, dict]] = []
    for r in rows:
        title = (r["职位名称"] or "").strip()
        if not title or _is_management_title(title) or r["职位编码"] in picked_codes or title in seen_titles:
            continue
        if not any(k in title for k in title_keywords):
            continue
        if any(k in title for k in exclude_title_keywords):
            continue
        jd = r.get("职位描述") or ""
        if exclude_non_cs and any(k in jd for k in AI_JOB_EXCLUDE_KEYWORDS):
            continue
        low = jd.lower()
        hits = sum(1 for k in content_keywords if k.lower() in low)
        if hits < min_content:
            continue
        score = hits * 10
        if not any(k in title for k in SENIOR_TITLE_KEYWORDS):
            score += 15
        if "实习" in title:
            score -= 30
        # 方向标题与目标方向越贴合，代表岗优先级越高（如优先“大模型应用开发”而不是泛 Agent 岗）
        for kw, bonus in (
            ("大模型应用", 12), ("大模型开发", 12), ("大模型工程", 12), ("大模型软件", 12),
            ("AI应用", 10), ("AI全栈", 8), ("Agent", 8), ("智能体", 8), ("Harness", 6),
        ):
            if kw in title:
                score += bonus
                break
        if penalize_research:
            if "博士" in jd:
                score -= 20
            if any(k in jd for k in ("论文", "期刊")):
                score -= 6
        if any(k in (r.get("所属行业") or "") for k in IT_INDUSTRY_KEYWORDS):
            score += 5
        scored.append((score, r))
    scored.sort(key=lambda x: (-x[0], x[1]["职位编码"]))
    picked = [r for _, r in scored[:1]]
    for r in picked:
        picked_codes.add(r["职位编码"])
        seen_titles.add((r["职位名称"] or "").strip())
    return picked


def _pick_ops_fallback_jobs(rows: list[dict], picked_codes: set[str], seen_titles: set[str]) -> list[dict]:
    """无独立运维标题时，从现有技术支持/实施/测试 JD 中按运维技能密度选代表岗。"""
    scored: list[tuple[int, dict]] = []
    for r in rows:
        title = (r["职位名称"] or "").strip()
        if title not in ("技术支持工程师", "实施工程师", "测试工程师"):
            continue
        if _is_management_title(title) or _is_hardware_test_job(title, r.get("职位描述") or ""):
            continue
        if r["职位编码"] in picked_codes or title in seen_titles:
            continue
        low = (r.get("职位描述") or "").lower()
        hits = sum(1 for k in OPS_CONTENT_KEYWORDS if k.lower() in low)
        if hits < 4:
            continue
        scored.append((hits, r))
    scored.sort(key=lambda x: (-x[0], x[1]["职位编码"]))
    picked = [r for _, r in scored[:1]]
    for r in picked:
        picked_codes.add(r["职位编码"])
        seen_titles.add((r["职位名称"] or "").strip())
    return picked


def _matrix_job_display(title: str, jd: str, industry: str) -> str:
    """方向列表展示名：泛化岗位按方向补全可理解标签，明确标题保持原样。"""
    title = (title or "").strip()
    low = (jd or "").lower()
    if title == "科研人员" and any(k in low or k in (jd or "") for k in AI_JOB_KEYWORDS[:8]):
        return "科研人员（AI/算法）"
    if title in ("技术支持工程师", "实施工程师", "测试工程师") and not _is_hardware_test_job(title, jd or ""):
        hits = sum(1 for k in OPS_CONTENT_KEYWORDS if k.lower() in low)
        if hits >= 4:
            return f"{title}（运维方向代表岗）"
    return title


def _direction_adjusted_total(
    total: float, core_groups: tuple[tuple[str, ...], ...], student_skills: set[str]
) -> float:
    """方向推荐校准分：取核心技能子组最高命中率，覆盖率越低折扣越大。"""
    if not core_groups:
        return float(total)
    best_ratio = 0.0
    for group in core_groups:
        if not group:
            continue
        hits = sum(1 for s in group if s in student_skills)
        best_ratio = max(best_ratio, hits / len(group))
    factor = max(0.15, min(1.0, best_ratio * 2.2))
    return round(float(total) * factor, 1)


def matrix_job_pool() -> list[dict]:
    """矩阵岗位池（列收敛口径）：仅纳入已校准且 JD 有效（非空壳短 JD）的方向代表岗。

    - 保留面向计算机类学生的技术方向（is_it_job），过滤销售/运营/审核/法务与管理岗噪声；
    - 同一职位名称只保留一个代表岗，让「方向推荐」是方向粒度而非招聘帖粒度；
    - 硬门槛 is_calibrated=1：矩阵内每个方向代表岗都经过人工校准，未校准岗位不得进入；
    - 额外纳入 AI/算法/数据/测试开发/运维代表岗，解决算法/数据/AI 应用学生无方向可选的问题。
    """
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT j.职位编码, j.职位名称, j.所属行业, j.职位描述, p.is_calibrated "
            "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
            "WHERE p.portrait_json IS NOT NULL AND p.is_calibrated = 1"
        ).fetchall()
    finally:
        conn.close()
    # 短 JD 过滤：仅保留有实质描述的岗位，避免“岗位职责：”“岗位要求”类空壳样本进入方向池
    all_rows = [dict(r) for r in rows if has_substantive_jd(r["职位描述"])]
    it_rows = [
        r for r in all_rows
        if is_it_job(r["职位名称"], r["所属行业"])
        and not _is_management_title(r["职位名称"])
        and not _is_hardware_test_job(r["职位名称"], r.get("职位描述") or "")
        and any(k in (r["职位名称"] or "") for k in MATRIX_CORE_TITLE_KEYWORDS)
    ]
    calibrated, calibrated_titles = [], set()
    for r in it_rows:
        if not r["is_calibrated"]:
            continue
        title = (r["职位名称"] or "").strip()
        if title in calibrated_titles:
            continue
        calibrated_titles.add(title)
        calibrated.append(r)
    others = [r for r in it_rows if not r["is_calibrated"]]
    seen_titles = set(calibrated_titles)
    picked_codes = {r["职位编码"] for r in calibrated}
    # 补充方向代表岗：优先公开小样本中的明确岗位标题；缺失时回退现有数据（科研人员/运维方向近似）
    supplements: list[dict] = []
    ai_app = _pick_direction_jobs(
        all_rows, AI_APP_TITLE_KEYWORDS, AI_APP_CONTENT_KEYWORDS, picked_codes, seen_titles,
        min_content=2, penalize_research=True, exclude_non_cs=True,
    )
    alg = _pick_direction_jobs(
        all_rows, ALGORITHM_TITLE_KEYWORDS, ALGORITHM_CONTENT_KEYWORDS, picked_codes, seen_titles,
        min_content=2, exclude_title_keywords=ALGORITHM_EXCLUDE_TITLE_KEYWORDS,
        penalize_research=True, exclude_non_cs=True,
    )
    supplements.extend(ai_app + alg)
    if not ai_app and not alg:
        supplements.extend(_pick_ai_algorithm_jobs(all_rows, picked_codes, seen_titles))
    supplements.extend(_pick_direction_jobs(
        all_rows, DATA_TITLE_KEYWORDS, DATA_CONTENT_KEYWORDS, picked_codes, seen_titles, min_content=2,
    ))
    supplements.extend(_pick_direction_jobs(
        all_rows, TESTDEV_TITLE_KEYWORDS, TESTDEV_CONTENT_KEYWORDS, picked_codes, seen_titles, min_content=2,
    ))
    ops_reps = _pick_direction_jobs(
        all_rows, OPS_TITLE_KEYWORDS, OPS_CONTENT_KEYWORDS, picked_codes, seen_titles, min_content=2,
    )
    if not ops_reps:
        ops_reps = _pick_ops_fallback_jobs(all_rows, picked_codes, seen_titles)
    supplements.extend(ops_reps)
    # 行业按 IT 岗位数取前 N 个（校准岗/补充岗已覆盖的行业不重复取代表岗）；每行业 1 条不重名代表岗
    ind_count = Counter((r["所属行业"] or "").strip() for r in it_rows)
    calibrated_inds = {(r["所属行业"] or "").strip() for r in calibrated}
    top_industries = [ind for ind, _ in ind_count.most_common()
                      if ind and ind not in calibrated_inds][:MATRIX_INDUSTRY_LIMIT]
    reps = []
    for ind in top_industries:
        for r in others:
            if (r["所属行业"] or "").strip() != ind:
                continue
            title = (r["职位名称"] or "").strip()
            if r["职位编码"] in picked_codes or title in seen_titles:
                continue
            reps.append(r)
            picked_codes.add(r["职位编码"])
            seen_titles.add(title)
            break
    pool, seen = [], set()
    for r in calibrated + supplements + reps:
        if r["职位编码"] in seen:
            continue
        seen.add(r["职位编码"])
        pool.append({
            "job_code": r["职位编码"],
            "职位名称": _matrix_job_display(r["职位名称"], r.get("职位描述") or "", r.get("所属行业") or ""),
            "所属行业": r["所属行业"] or "",
            "已校准": bool(r["is_calibrated"]),
        })
    return pool


def matrix_student_pool(limit: int = MATRIX_LIMIT_STUDENTS) -> list[dict]:
    """学生池：全部学生，超出按 id 倒序取最近 N 条。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, name FROM students ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    finally:
        conn.close()
    return [{"student_id": r["id"], "name": r["name"] or f"学生{r['id']}"} for r in rows]


def compute_student_directions(student_id: int, limit: int = 4) -> list[dict]:
    """按方向矩阵同一口径为单个学生现算方向推荐（不依赖已落库矩阵，不写库）。

    用于 Agent 首次查询或画像更新后自动补齐推荐，避免要求用户确认整批重算。
    """
    jobs = matrix_job_pool()
    if not jobs:
        return []
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT profile_json FROM students WHERE id = ?", (int(student_id),)
        ).fetchone()
    finally:
        conn.close()
    try:
        profile = json.loads(row["profile_json"]) if row else {}
    except (ValueError, TypeError):
        profile = {}
    matcher = get_matcher()
    matched, _ = extract_student_skills(profile, matcher)
    student_skills = set(matched)
    rows = []
    for job in jobs:
        try:
            result = run_match(student_id, job["job_code"], None, allow_llm=False)
        except Exception:  # noqa: BLE001 单方向失败不影响其他方向
            continue
        core = core_skill_groups_for_title(job["职位名称"])
        adjusted = _direction_adjusted_total(result["总分"], core, student_skills)
        rows.append({"岗位": job["职位名称"], "分数": round(float(adjusted), 1)})
    rows.sort(key=lambda r: r["分数"], reverse=True)
    return rows[:limit]


def run_matrix_task(progress, limit_students: int = MATRIX_LIMIT_STUDENTS) -> dict:
    """矩阵预计算任务主体：岗位池 × 学生池 run_match(allow_llm=False) 逐对落库。

    result_json 裁剪证据链（保 总分/等级/维度得分/技能命中缺失）控体积。
    返回 {batch_id, 岗位数, 学生数, 组合数, 耗时_s}。
    """
    import time

    started = time.perf_counter()
    jobs = matrix_job_pool()
    students = matrix_student_pool(limit_students)
    total = len(jobs) * len(students)
    if total == 0:
        return {"组合数": 0, "提示": "暂无数据"}

    matcher = get_matcher()
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        from server.app.services.matching import extract_student_skills

        student_skill_sets: dict[int, set[str]] = {}
        for student in students:
            row = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (student["student_id"],)
            ).fetchone()
            try:
                profile = json.loads(row["profile_json"]) if row else {}
            except (ValueError, TypeError):
                profile = {}
            matched, _ = extract_student_skills(profile, matcher)
            student_skill_sets[student["student_id"]] = set(matched)
        jobs_with_core = [
            (
                j,
                core_skill_groups_for_title(j["职位名称"]),
            )
            for j in jobs
        ]
        # batch_id 用本任务在 tasks 表的下一个自增 id 预估不可靠，改为时间戳批次
        batch_id = time.strftime("matrix_%Y%m%d_%H%M%S")
        done = 0
        for student in students:
            for job, core_skills in jobs_with_core:
                try:
                    result = run_match(student["student_id"], job["job_code"], None, allow_llm=False)
                except Exception:
                    continue  # 单点失败不中断整批（如学生画像损坏）
                adjusted_total = _direction_adjusted_total(
                    result["总分"], core_skills, student_skill_sets.get(student["student_id"], set())
                )
                # 方向推荐等级与单岗匹配等级分开命名，避免被误读为最终匹配结论
                grade = "推荐度较高" if adjusted_total >= 75 else ("推荐度中等" if adjusted_total >= 55 else "推荐度较低")
                slim = {k: v for k, v in result.items() if k != "dimensions"}
                slim["总分"] = adjusted_total
                slim["匹配等级"] = grade
                slim["dimension_scores"] = {
                    d["维度"]: d["得分"] for d in result.get("dimensions", [])
                }
                save_match_result(
                    conn, student["student_id"], job["job_code"], "matrix",
                    slim, batch_id=batch_id,
                )
                conn.commit()
                done += 1
            progress(int(done / total * 95), f"更新方向推荐 {done}/{total}")
    finally:
        conn.close()
    return {
        "batch_id": batch_id, "岗位数": len(jobs), "学生数": len(students),
        "组合数": done, "耗时_s": round(time.perf_counter() - started, 1),
    }


def get_matrix(
    limit_students: int = MATRIX_LIMIT_STUDENTS,
    allowed_student_ids: set[int] | None = None,
) -> dict:
    """读取最新 batch_id 的矩阵数据（ECharts heatmap 直接可用 + 单元格下钻明细）。

    明细键为 "student_id|job_code"，含 等级/维度得分/命中技能/缺失技能，
    供前端点击热力图单元格下钻展示（落库时已裁剪证据链）。
    allowed_student_ids 非空时仅返回当前访问者可见学生（归属隔离）。
    """
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        row = conn.execute(
            "SELECT batch_id, MAX(id) FROM match_results WHERE source='matrix' AND batch_id != ''"
        ).fetchone()
        batch_id = row["batch_id"] if row else ""
        if not batch_id:
            return {"提示": "尚无矩阵结果，请点击右上角「重算匹配矩阵」", "batch_id": None}
        rows = conn.execute(
            "SELECT student_id, job_code, total, result_json, created_at FROM match_results "
            "WHERE source='matrix' AND batch_id = ? ORDER BY id",
            (batch_id,),
        ).fetchall()
        if allowed_student_ids is not None:
            rows = [r for r in rows if int(r["student_id"]) in allowed_student_ids]
        from server.app.core.db import ensure_learning_tables
        ensure_learning_tables(conn)
        # 画像最近更新时间：profile_history 最新归档 或 students.created_at
        profile_updates = {
            int(r["student_id"]): (r["t"] or "")
            for r in conn.execute(
                "SELECT s.id AS student_id, COALESCE((SELECT MAX(ph.archived_at) FROM profile_history ph"
                " WHERE ph.student_id = s.id), s.created_at) AS t FROM students s"
            ).fetchall()
        }
    finally:
        conn.close()

    # 学生超出上限时按 match_results 内最近学生截断
    pairs = [(r["student_id"], r["job_code"], r["total"], r["result_json"]) for r in rows]
    student_ids = list(dict.fromkeys(s for s, _, _, _ in pairs))[:limit_students]
    keep = set(student_ids)
    pairs = [p for p in pairs if p[0] in keep]

    conn = get_conn()
    try:
        id_name = {
            r["id"]: (r["name"] or f"学生{r['id']}")
            for r in conn.execute("SELECT id, name FROM students").fetchall()
        }
        job_info = {
            r["职位编码"]: (
                _matrix_job_display(r["职位名称"], r["职位描述"] or "", r["所属行业"] or ""),
                r["所属行业"] or "",
                bool(r["is_calibrated"]),
            )
            for r in conn.execute(
                "SELECT j.职位编码, j.职位名称, j.所属行业, j.职位描述, p.is_calibrated "
                "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码"
            ).fetchall()
        }
    finally:
        conn.close()

    students = [{"student_id": s, "name": id_name.get(s, f"学生{s}")} for s in student_ids]
    built_at = min((r["created_at"] for r in rows), default="")
    stale_students = [
        int(s) for s in student_ids
        if built_at and profile_updates.get(int(s), "") > built_at
    ]
    job_codes = list(dict.fromkeys(j for _, j, _, _ in pairs))
    jobs = [{"job_code": j, "职位名称": job_info.get(j, (j, "", False))[0],
             "所属行业": job_info.get(j, ("", "", False))[1],
             "已校准": job_info.get(j, ("", "", False))[2]} for j in job_codes]
    matrix = [[None] * len(job_codes) for _ in student_ids]
    s_index = {s: i for i, s in enumerate(student_ids)}
    j_index = {j: i for i, j in enumerate(job_codes)}
    details: dict[str, dict] = {}
    for s, j, total, raw in pairs:
        matrix[s_index[s]][j_index[j]] = round(float(total), 1)
        try:
            slim = json.loads(raw or "{}")
        except json.JSONDecodeError:
            slim = {}
        sm = slim.get("技能匹配") or {}
        details[f"{s}|{j}"] = {
            "等级": slim.get("匹配等级"),
            "维度得分": slim.get("dimension_scores") or {},
            "要求技能": sm.get("required_skills") or [],
            "命中技能": sm.get("matched_skills") or [],
            "缺失技能": sm.get("missing_skills") or [],
        }
    return {
        "batch_id": batch_id,
        "built_at": built_at,
        "stale": bool(stale_students),
        "stale_students": stale_students,
        "口径说明": "方向推荐指数基于已校准方向代表岗的确定性估算，并综合岗位核心技能命中率校准，与单岗位精准匹配总分口径不同；最终结论请点击去匹配查看四方面得分依据",
        "数据覆盖说明": f"方向推荐仅覆盖 {len(jobs)} 个已校准核心技术方向代表岗，非全量岗位排名；数据为离线采样快照，非实时全量招聘市场，其他岗位可在岗位画像库搜索后做单岗匹配",
        "岗位": jobs, "学生": students, "matrix": matrix, "明细": details,
    }
