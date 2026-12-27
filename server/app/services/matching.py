# -*- coding: utf-8 -*-
"""人岗匹配引擎（SubTask 5.1 / 5.2）。

匹配路线：技能词典确定性匹配为主，长尾走 RAG 高置信归一（sim≥0.85）+ LLM 低置信兜底；
四维加权评分（基础要求/职业技能/职业素养/发展潜力，默认 0.2/0.4/0.2/0.2，可自定义）；
每个维度附证据链（岗位要求依据 vs 学生信息依据），保证可解释、可回归。

确定性部分（词典扫描、四维评分、证据组装）不依赖 LLM，可单测；
唯一 LLM 调用点是长尾技能的 resolve_longtail。
"""

import re

from server.app.core.db import get_conn
from server.app.core.lexicon import LexiconMatcher, get_matcher

DEFAULT_WEIGHTS = {"基础要求": 0.2, "职业技能": 0.4, "职业素养": 0.2, "发展潜力": 0.2}
DIM_ORDER = ["基础要求", "职业技能", "职业素养", "发展潜力"]

EDU_RANK = {"专科": 1, "大专": 1, "本科": 2, "硕士": 3, "研究生": 3, "博士": 4}
EDU_TEXT_RE = re.compile(r"学历不限|大专|专科|本科|硕士|研究生|博士")
EDU_DEGREE_RE = re.compile(r"本科|硕士|博士|大专|专科|研究生")
EDU_REQ_RE = re.compile(
    r"(?:学历|学位)[^。；;\n]{0,12}(?:本科|硕士|博士|大专|专科|研究生)"
    r"|(?:本科|硕士|博士|大专|专科|研究生)(?:及以上|以上)?(?:学历|学位)"
    r"|(?:学历不限|不限学历)"
)
EXP_RE = re.compile(
    r"(?:至少|不少于|需|要求)?\s*(\d+)\s*年(?:以上)?[^，。；;！!？?\n]{0,20}?经验"
    r"|经验[：:]{0,2}\s*(\d+)\s*年"
)
SENT_SPLIT_RE = re.compile(r"[。；;！!？?\n]")
CLAUSE_SPLIT_RE = re.compile(r"[。；;！!？?\n，,]")
ANY_OF_RE = re.compile(
    r"(一种或数种|一种或多种|一种或几种|任意一种|任一|至少(?:一种|一门|一项|一个|1种|1门|1项|1个)|"
    r"其中之一|其中一种|一种即可|任选其一|"
    r"以下[^。；;\n]{0,24}中的[^。；;\n]{0,8}(?:一种|一项|一个|一门))"
)
BONUS_RE = re.compile(r"(优先|加分|更佳|锦上添花)")
COMPOUND_TEST_LABELS = ("功能", "数据", "接口", "性能", "自动化", "驻场", "单元")

STUDENT_LEVEL_SCORE = {"强": 1.0, "中": 0.7, "弱": 0.4}
NEUTRAL = 0.5  # 岗位未明确 / 学生未体现 时的中性分
UNKNOWN_SKILL_SCORE = 30.0  # JD 未识别出词表技能时的低置信分（不得用中性 50 抬高无依据岗位）
LONGTAIL_MAX = 5  # 单次匹配最多触发长尾归一的术语数（控制成本）
CORE_SKILL_MISSING_FACTOR = 0.4  # 岗位标题方向核心技能明确要求但学生未命中时，职业技能折算系数

# 岗位标题方向 → 核心技能子组（矩阵方向校准与单岗匹配标题核心校验共用，避免两处口径漂移）
JOB_CORE_SKILLS: dict[str, tuple[tuple[str, ...], ...]] = {
    "java": (("Java", "Spring", "Spring Boot", "Spring Cloud", "Spring MVC", "MyBatis", "MyBatis-Plus", "JVM", "微服务", "分布式"),),
    "frontend": (("前端开发", "HTML", "CSS", "JavaScript", "TypeScript", "Vue", "React", "Next.js", "Vite", "Webpack"),),
    "test": (("功能测试", "接口测试", "自动化测试", "性能测试", "测试用例", "pytest", "Postman", "Selenium", "JMeter", "Jenkins"),),
    "cpp": (("C++", "嵌入式", "汇编", "AUTOSAR", "CAN总线", "单片机"),),
    "ai": (
        ("Python", "RAG", "Prompt工程", "Function Calling", "Pydantic", "LangChain", "结构化输出", "大模型"),
        ("Python", "机器学习", "深度学习", "PyTorch", "TensorFlow", "Transformer", "目标检测", "图像分类", "模型压缩", "数据标注"),
    ),
    "data": (("SQL", "Python", "Hive", "Spark", "Flink", "Hadoop", "Kafka", "ETL", "数据仓库", "Pandas"),),
    "ops": (("Linux", "Shell", "Docker", "Kubernetes", "Nginx", "Jenkins", "Prometheus", "Grafana", "Zabbix", "MySQL"),),
}


def core_skill_groups_for_title(title: str) -> tuple[tuple[str, ...], ...]:
    """按岗位标题识别方向核心技能子组；识别不到返回空元组（不参与折算）。"""
    title = (title or "").strip()
    low = title.lower()
    if any(k in title for k in ("运维", "SRE", "稳定性", "DevOps", "devops")):
        return JOB_CORE_SKILLS["ops"]
    if any(k in title for k in ("数据开发", "大数据", "数据分析", "数仓", "数据仓库")):
        return JOB_CORE_SKILLS["data"]
    if any(k in title for k in ("科研人员", "算法", "人工智能", "大模型", "AI应用", "AI 应用", "Agent", "智能体", "AIGC", "Harness")):
        return JOB_CORE_SKILLS["ai"]
    if any(k in low for k in ("java",)):
        return JOB_CORE_SKILLS["java"]
    if any(k in title for k in ("前端", "Vue", "React")):
        return JOB_CORE_SKILLS["frontend"]
    if "测试" in title:
        return JOB_CORE_SKILLS["test"]
    if "C++" in title or "C/C++" in title:
        return JOB_CORE_SKILLS["cpp"]
    return ()

# 多岗位对比内置权重预设（一期B）：对比内共享一套权重做控制变量，前端快捷回填滑杆
WEIGHT_PRESETS = {
    "均衡": {"基础要求": 0.2, "职业技能": 0.4, "职业素养": 0.2, "发展潜力": 0.2},
    "重技能": {"基础要求": 0.15, "职业技能": 0.55, "职业素养": 0.15, "发展潜力": 0.15},
    "重潜力": {"基础要求": 0.1, "职业技能": 0.3, "职业素养": 0.2, "发展潜力": 0.4},
}


def normalize_weights(weights: dict | None) -> dict:
    """校验并归一化权重（和为 1）；非法输入回落默认值。"""
    if not weights:
        return dict(DEFAULT_WEIGHTS)
    cleaned = {}
    for dim in DIM_ORDER:
        value = weights.get(dim)
        if not isinstance(value, (int, float)) or not 0 <= value <= 1:
            return dict(DEFAULT_WEIGHTS)
        cleaned[dim] = float(value)
    total = sum(cleaned.values())
    if total <= 0:
        return dict(DEFAULT_WEIGHTS)
    return {dim: value / total for dim, value in cleaned.items()}


def _sentence_evidence(text: str, pattern: re.Pattern, limit: int = 1) -> list[str]:
    """取文本中命中正则的句子（作为证据引用）。"""
    found = []
    for sent in SENT_SPLIT_RE.split(text or ""):
        sent = sent.strip()
        if sent and pattern.search(sent):
            found.append(sent)
            if len(found) >= limit:
                break
    return found


def extract_student_skills(
    profile: dict, matcher: LexiconMatcher, include_extra_scan: bool = True
) -> tuple[dict, list[str]]:
    """学生画像 → 词表技能集合。

    返回 (matched: {技能名: 学生依据条目}, unmatched: [原始条目])。
    依据条目为"技能名：掌握程度"原文，供证据链引用。
    专业技能条目同时扫描名称与说明文本：分组技能名（如 HTML5/CSS3/JavaScript）
    或中文分组名（如"数据库与中间件：熟悉 MySQL、Redis"）都能命中标准技能。
    include_extra_scan=False 时只识别专业技能列表（评估集口径，与标注真值可比）；
    项目/实习扫描仅作为产品侧掌握证据，不影响评估。
    """
    matched: dict[str, str] = {}
    unmatched: list[str] = []
    for item in profile.get("专业技能", []) or []:
        text = str(item or "").strip()
        if not text:
            continue
        name = re.split(r"[：:]", text, maxsplit=1)[0].strip()
        normalized = matcher.match_name(name)
        if normalized:
            matched.setdefault(normalized, text)
        # 无论名称是否命中，都扫描整条说明，捕获分组描述里的多个标准技能
        scanned = matcher.scan(text)
        for skill in scanned:
            matched.setdefault(skill, text)
        if not normalized and not scanned:
            unmatched.append(text)
    # 等价蕴含：掌握 HTML5/CSS3 即具备 HTML/CSS 基础，避免岗位按 HTML/CSS 表述时误报缺失
    for implied_by, implied in (("HTML5", "HTML"), ("CSS3", "CSS")):
        if implied_by in matched and implied not in matched:
            matched[implied] = matched[implied_by]
    if include_extra_scan:
        # 项目/实习中的技能算掌握证据；证书名称（如软考项目管理）不作为实操技能证据
        extra_text = "；".join(profile.get("项目经历", []) + profile.get("实习经历", []))
        for name in matcher.scan(extra_text):
            matched.setdefault(name, f"项目/实习经历中提及：{name}")
    return matched, unmatched


def _edu_requirements(jd_text: str) -> tuple[list[str], list[str]]:
    """抽取学历要求短语与去重后的学历词（避免把导师简介里的“博士”当学历门槛）。"""
    snippets: list[str] = []
    for m in EDU_REQ_RE.finditer(jd_text or ""):
        snippet = m.group(0).strip()
        if snippet and snippet not in snippets:
            snippets.append(snippet)
    if any("不限" in s for s in snippets):
        return snippets, ["不限"]
    degrees: list[str] = []
    for s in snippets:
        for d in EDU_DEGREE_RE.findall(s):
            if d not in degrees:
                degrees.append(d)
    return snippets, degrees


def score_basic_requirements(jd_text: str, profile: dict) -> dict:
    """基础要求维度：学历门槛 + 经验年限，逐项证据。"""
    details = []

    edu_snippets, edu_hits = _edu_requirements(jd_text or "")
    student_edu = profile.get("学历", "") or "画像未体现"
    student_rank = EDU_RANK.get(student_edu, 0)
    if not edu_hits or "不限" in edu_hits:
        edu_score, edu_note = 1.0, "JD 未设学历门槛"
        edu_job_evidence = "JD 未提及学历要求"
    else:
        required = max(EDU_RANK.get(e, 2) for e in edu_hits)
        edu_job_evidence = "；".join(edu_snippets[:2])
        if student_rank == 0:
            edu_score, edu_note = NEUTRAL, f"学生学历未体现，无法确认是否满足'{edu_hits[0]}'要求"
        elif student_rank >= required:
            edu_score, edu_note = 1.0, f"学生{student_edu}满足 JD 要求（{'/'.join(edu_hits)}）"
        else:
            edu_score, edu_note = 0.3, f"学生{student_edu}低于 JD 要求（{'/'.join(edu_hits)}）"
    details.append({
        "项": "学历", "得分": round(edu_score * 100, 1),
        "岗位依据": edu_job_evidence, "学生依据": student_edu, "说明": edu_note,
    })

    exp_years = [
        int(m.group(1) or m.group(2))
        for m in EXP_RE.finditer(jd_text or "")
        if (m.group(1) or m.group(2))
    ]
    required_years = max(exp_years) if exp_years else 0
    internships = profile.get("实习经历", []) or []
    if required_years <= 0:
        exp_score, exp_note = 1.0, "JD 未设经验年限门槛"
        exp_job_evidence = "JD 未提及经验年限"
    else:
        exp_job_evidence = _sentence_evidence(jd_text, EXP_RE)
        if internships:
            exp_score = 0.5
            exp_note = f"JD 要求 {required_years} 年经验；学生为应届，有 {len(internships)} 段实习可部分弥补"
        else:
            exp_score = 0.3
            exp_note = f"JD 要求 {required_years} 年经验；学生为应届且无实习记录"
    details.append({
        "项": "经验年限", "得分": round(exp_score * 100, 1),
        "岗位依据": exp_job_evidence, "学生依据": f"实习 {len(internships)} 段", "说明": exp_note,
    })

    score = (edu_score + exp_score) / 2 * 100
    return {"score": round(score, 1), "details": details}


_TEST_ENUM_RE = re.compile(
    r"(功能|数据|接口|性能|自动化|驻场|单元)\s*(?:、|或|和|/|及)\s*"
    r"(功能|数据|接口|性能|自动化|驻场|单元)"
)
# “TensorFlow、PyTorch等深度学习框架”类列举：认作任一满足，而非逐项必需
_ETC_GROUP_RE = re.compile(
    r"[、/][^，。；;\n]{0,40}?等[^，。；;\n]{0,12}"
    r"(?:框架|语言|工具|技术|数据库|中间件|平台|组件|库|软件|系统|方向)"
)
_SKILL_VERB_RE = re.compile(r"(熟悉|掌握|精通|熟练|了解|使用|具备|开发|应用|设计|实现)")
_MAJOR_CLAUSE_RE = re.compile(r"专业")


def _scan_clause_skills(clause: str, matcher: LexiconMatcher) -> list[str]:
    """扫描单个 JD 分句中的技能；仅对并列枚举补全“功能、数据或接口测试”这类拆写。"""
    hits = list(matcher.scan(clause or ""))
    if "测试" in (clause or "") and _TEST_ENUM_RE.search(clause or ""):
        for label in COMPOUND_TEST_LABELS:
            name = f"{label}测试"
            if label in clause and name in matcher.patterns and name not in hits:
                hits.append(name)
    return hits


def extract_job_requirements(jd_text: str, matcher: LexiconMatcher) -> dict:
    """把 JD 解析成结构化技能要求组（必需 / 任一满足）与加分项。

    - 分句内出现“一种或数种/任一/至少一种”等表述时，整句技能组成一个任一满足组；
    - 出现“优先/加分”的分句归为加分项，不进入必需技能分母；
    - 其余命中技能逐项作为必需技能。
    """
    groups: list[dict] = []
    bonus: list[str] = []
    seen_required: set[str] = set()
    seen_any_groups: set[tuple[str, ...]] = set()
    for raw_clause in CLAUSE_SPLIT_RE.split(jd_text or ""):
        clause = raw_clause.strip(" \t:：-—•·")
        if not clause:
            continue
        # “自然语言处理、机器学习等相关专业”属于专业背景要求，不是技能要求，避免误计缺失技能
        if _MAJOR_CLAUSE_RE.search(clause) and not _SKILL_VERB_RE.search(clause):
            continue
        hits = _scan_clause_skills(clause, matcher)
        if not hits:
            continue
        etc_group = len(hits) >= 2 and "等" in clause and bool(_ETC_GROUP_RE.search(clause))
        if BONUS_RE.search(clause) and not ANY_OF_RE.search(clause) and not etc_group:
            for h in hits:
                if h not in bonus:
                    bonus.append(h)
            continue
        if ANY_OF_RE.search(clause) or etc_group:
            candidates = [h for h in hits if h not in seen_required]
            if not candidates:
                continue
            key = tuple(sorted(candidates))
            if key in seen_any_groups:
                continue
            seen_any_groups.add(key)
            groups.append({"类型": "任一", "技能": candidates, "依据句": clause[:160]})
            continue
        for h in hits:
            if h in seen_required:
                continue
            seen_required.add(h)
            groups.append({"类型": "必需", "技能": [h], "依据句": clause[:160]})
    bonus = [b for b in bonus if b not in seen_required]
    return {"groups": groups, "bonus_skills": bonus}


def score_vocational_skills(
    jd_text: str,
    matched: dict,
    longtail_records: list[dict],
    matcher: LexiconMatcher,
    job_title: str = "",
) -> dict:
    """职业技能维度：按结构化要求组（必需 / 任一满足）对照学生技能集，逐项证据。

    job_title 非空时做岗位方向核心技能校验：标题方向的核心技能已被 JD 明确要求、
    但学生一项都未命中（如前端背景投 Java 岗，仅靠“任选语言”条款满足任一语言组）时，
    职业技能按 CORE_SKILL_MISSING_FACTOR 折算，避免单岗分数虚高。
    """
    req = extract_job_requirements(jd_text, matcher)
    groups = req["groups"]
    bonus_skills = req["bonus_skills"]
    if not groups:
        return {
            "score": UNKNOWN_SKILL_SCORE,
            "details": [],
            "summary": "岗位描述未识别到明确技能要求，技能维度按较低分处理",
            "required_skills": [],
            "matched_skills": [],
            "missing_skills": [],
            "bonus_skills": bonus_skills,
            "requirement_groups": [],
            "longtail_records": longtail_records,
            "核心技能未命中": [],
            "技能要求未识别": True,
        }

    items = []
    matched_names: list[str] = []
    missing_names: list[str] = []
    hit_groups = 0
    for g in groups:
        candidates = g["技能"]
        hits = [name for name in candidates if name in matched]
        if hits:
            hit_groups += 1
            for name in hits:
                if name not in matched_names:
                    matched_names.append(name)
        else:
            for name in candidates:
                if name not in missing_names:
                    missing_names.append(name)
        if g["类型"] == "任一":
            label = "任一：" + "/".join(candidates)
            if hits:
                student_basis = "；".join(f"{name}：{matched[name]}" for name in hits)
            else:
                student_basis = "画像未体现任一所列技能"
        else:
            label = candidates[0]
            student_basis = matched[candidates[0]] if hits else "画像未体现该技能"
        items.append({
            "技能": label,
            "状态": "匹配" if hits else "缺失",
            "岗位依据": [g["依据句"]],
            "学生依据": student_basis,
        })

    required_flat: list[str] = []
    for g in groups:
        for name in g["技能"]:
            if name not in required_flat:
                required_flat.append(name)
    total = len(groups)
    score = round(hit_groups / total * 100, 1)
    has_any = any(g["类型"] == "任一" for g in groups)
    note = f"命中 {hit_groups}/{total} 项技能要求" + ("（含任一满足组）" if has_any else "")
    core_missed: list[str] = []
    core_groups = core_skill_groups_for_title(job_title) if job_title else ()
    if core_groups:
        required_set = set(required_flat)
        core_in_jd: list[str] = []
        for group in core_groups:
            for name in group:
                if name in required_set and name not in core_in_jd:
                    core_in_jd.append(name)
        if core_in_jd and not any(name in matched for name in core_in_jd):
            core_missed = core_in_jd[:5]
            score = round(score * CORE_SKILL_MISSING_FACTOR, 1)
            for name in core_missed:
                if name not in missing_names:
                    missing_names.append(name)
            note += (
                f"；岗位方向核心技能（{'、'.join(core_missed)}）未命中，"
                f"职业技能按 {int(CORE_SKILL_MISSING_FACTOR * 100)}% 折算"
            )
    if bonus_skills:
        note += f"；加分项：{'、'.join(bonus_skills[:5])}"
    return {
        "score": score,
        "details": items,
        "summary": note,
        "required_skills": required_flat,
        "matched_skills": matched_names,
        "missing_skills": missing_names,
        "bonus_skills": bonus_skills,
        "requirement_groups": groups,
        "longtail_records": longtail_records,
        "核心技能未命中": core_missed,
        "技能要求未识别": False,
    }


def score_soft_skills(job_portrait: dict, profile: dict, dims: list[str], label: str) -> dict:
    """职业素养 / 发展潜力共用：岗位画像维度文本 vs 学生维度强度。"""
    student_strength = profile.get("维度强度", {}) or {}
    student_basis = profile.get("维度依据", {}) or {}
    details, values = [], []
    for dim in dims:
        job_text = (job_portrait.get(dim) or "").strip()
        job_unclear = (not job_text) or ("未明确" in job_text)
        level = student_strength.get(dim, "画像未体现")
        level_label = "暂未体现" if level == "简历未体现" else level
        student_score = STUDENT_LEVEL_SCORE.get(level, NEUTRAL)
        # 岗位未明确该维度时，仍以学生自身证据强度计分（不再统一按中性 50 拉平）
        item_score = student_score
        values.append(item_score)
        details.append({
            "维度": dim,
            "得分": round(item_score * 100, 1),
            "岗位依据": "岗位描述未明确说明" if job_unclear else job_text,
            "学生依据": student_basis.get(dim) or f"强度：{level_label}",
            "说明": (
                f"画像中{dim}{level_label}；"
                + ("岗位描述未明确该维度，按学生证据强度计分" if job_unclear else "按学生强度计分")
            ),
        })
    score = round(sum(values) / len(values) * 100, 1)
    return {"score": score, "details": details}


def score_potential(job_portrait: dict, profile: dict) -> dict:
    """发展潜力维度：创新/实习强度 + 项目/证书/实习数量的确定性加成。"""
    soft = score_soft_skills(job_portrait, profile, ["创新能力", "实习能力"], "发展潜力")
    projects = profile.get("项目经历", []) or []
    certs = profile.get("证书清单", []) or []
    internships = profile.get("实习经历", []) or []
    project_bonus = min(len(projects), 3) / 3
    cert_bonus = min(len(certs), 3) / 3
    intern_bonus = 1.0 if internships else 0.0
    base = soft["score"] / 100
    score = (base * 0.6 + project_bonus * 0.2 + cert_bonus * 0.1 + intern_bonus * 0.1) * 100
    details = soft["details"] + [
        {"维度": "项目数量加成", "得分": round(project_bonus * 100, 1),
         "岗位依据": "—", "学生依据": f"{len(projects)} 个项目", "说明": "项目经历丰富度"},
        {"维度": "证书数量加成", "得分": round(cert_bonus * 100, 1),
         "岗位依据": f"岗位证书要求：{'、'.join(job_portrait.get('证书要求', []) or []) or '未明确'}",
         "学生依据": f"{len(certs)} 项证书", "说明": "证书持有多样性"},
        {"维度": "实习经历加成", "得分": round(intern_bonus * 100, 1),
         "岗位依据": "—", "学生依据": f"{len(internships)} 段实习", "说明": "是否有实习经历"},
    ]
    return {"score": round(score, 1), "details": details}


def resolve_student_longtails(
    unmatched: list[str], matcher: LexiconMatcher, mode: str = "rag"
) -> tuple[dict, list[dict]]:
    """长尾技能归一：RAG 高置信直判 + LLM 低置信兜底（Task 11 服务接入点）。

    mode="baseline" 为消融基线档：不做 RAG 召回，词表相似候选直接交 LLM 判断。
    """
    from server.app.rag.longtail import resolve_longtail, resolve_longtail_baseline

    extra: dict[str, str] = {}
    records: list[dict] = []
    for item in unmatched[:LONGTAIL_MAX]:
        term = re.split(r"[：:]", item, maxsplit=1)[0].strip()
        try:
            if mode == "baseline":
                result = resolve_longtail_baseline(term, matcher)
            else:
                result = resolve_longtail(term, matcher.scan)
        except Exception as exc:
            records.append({"term": term, "method": "error", "说明": f"技能名称识别失败：{exc}"})
            continue
        record = {
            "term": term,
            "method": result["method"],
            "normalized": result.get("normalized"),
            "similarity": result.get("similarity"),
            "evidence": result.get("evidence", []),
        }
        records.append(record)
        if result.get("normalized") and result.get("method") in ("rag_high", "llm"):
            extra.setdefault(result["normalized"], f"{item}（经{result['method']}归一）")
    return extra, records


def run_match(student_id: int, job_code: str, weights: dict | None = None, allow_llm: bool = True) -> dict:
    """执行一次人岗匹配，返回总分 + 四维分数 + 逐项证据链。

    allow_llm=False：跳过长尾 LLM 兜底（群体洞察矩阵预计算用，纯确定性可重跑；
    未归一长尾技能不参与评分，分数与完整口径存在系统性小差）。
    """
    conn = get_conn()
    try:
        student_row = conn.execute(
            "SELECT profile_json FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if student_row is None:
            raise ValueError(f"学生画像不存在：{student_id}")
        job_row = conn.execute("SELECT * FROM jobs WHERE 职位编码 = ?", (job_code,)).fetchone()
        if job_row is None:
            raise ValueError(f"岗位不存在：{job_code}")
        portrait_row = conn.execute(
            "SELECT portrait_json, is_calibrated FROM job_portraits WHERE job_code = ?", (job_code,)
        ).fetchone()
    finally:
        conn.close()

    import json

    profile = json.loads(student_row["profile_json"])
    job_portrait = json.loads(portrait_row["portrait_json"]) if portrait_row else {}
    jd_text = job_row["职位描述"] or ""
    matcher = get_matcher()

    # 1. 技能集合与长尾归一（mode 预留消融实验用，API 默认 rag；allow_llm=False 供矩阵预计算）
    matched, unmatched = extract_student_skills(profile, matcher)
    if unmatched and allow_llm:
        extra, longtail_records = resolve_student_longtails(unmatched, matcher)
        matched.update(extra)
    else:
        longtail_records = []

    # 2. 四维评分
    normalized = normalize_weights(weights)
    basic = score_basic_requirements(jd_text, profile)
    vocational = score_vocational_skills(
        jd_text, matched, longtail_records, matcher, job_title=job_row["职位名称"]
    )
    soft = score_soft_skills(job_portrait, profile, ["抗压能力", "沟通能力", "学习能力"], "职业素养")
    potential = score_potential(job_portrait, profile)

    dimension_scores = {
        "基础要求": basic["score"],
        "职业技能": vocational["score"],
        "职业素养": soft["score"],
        "发展潜力": potential["score"],
    }
    total = round(sum(normalized[d] * dimension_scores[d] for d in DIM_ORDER), 1)
    grade = "匹配度较高" if total >= 75 else ("匹配度中等" if total >= 55 else "匹配度较低")

    dimensions = [
        {"维度": "基础要求", "得分": basic["score"], "权重": round(normalized["基础要求"], 3),
         "加权得分": round(normalized["基础要求"] * basic["score"], 1), "证据链": basic["details"]},
        {"维度": "职业技能", "得分": vocational["score"], "权重": round(normalized["职业技能"], 3),
         "加权得分": round(normalized["职业技能"] * vocational["score"], 1),
         "证据链": {"summary": vocational["summary"], "items": vocational["details"]}},
        {"维度": "职业素养", "得分": soft["score"], "权重": round(normalized["职业素养"], 3),
         "加权得分": round(normalized["职业素养"] * soft["score"], 1), "证据链": soft["details"]},
        {"维度": "发展潜力", "得分": potential["score"], "权重": round(normalized["发展潜力"], 3),
         "加权得分": round(normalized["发展潜力"] * potential["score"], 1), "证据链": potential["details"]},
    ]

    return {
        "student_id": student_id,
        "job_code": job_code,
        "职位名称": job_row["职位名称"],
        "总分": total,
        "匹配等级": grade,
        "weights_used": normalized,
        "dimensions": dimensions,
        "技能匹配": {
            "required_skills": vocational["required_skills"],
            "matched_skills": vocational["matched_skills"],
            "missing_skills": vocational["missing_skills"],
            "bonus_skills": vocational.get("bonus_skills", []),
            "requirement_groups": vocational.get("requirement_groups", []),
            "方向核心技能未命中": vocational.get("核心技能未命中", []),
            "技能要求未识别": bool(vocational.get("技能要求未识别", False)),
            "长尾归一记录": longtail_records,
        },
        "岗位画像已校准": bool(portrait_row["is_calibrated"]) if portrait_row else False,
    }
