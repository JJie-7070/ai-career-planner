# -*- coding: utf-8 -*-
"""学习计划服务（扩展迭代三期 3.3）。

计划 = 学生资产，与报告解耦：
- 播种源：最新报告的行动计划快照复制（首选）/ match_results 短板（无报告时）/
  面试演练薄弱技能（复盘回填，前端经 sessionStorage 传入 weak_skills）
- LLM 一次调用把种子事项细化为里程碑任务（事项+预计投入+验收标准+资源起点），
  输入含"每周可投入小时数"校准；thinking=False + cache
- 里程碑式而非周历式：不替学生排课表，学生按自己节奏推进

被动评估提醒：画像更新时间 = profile_history 最新 archived_at（无历史则
students.created_at），无推送渠道（无登录），提醒由前端被动计算。
"""

import json
import re

from pydantic import BaseModel, Field

from server.app.core.db import ensure_learning_tables, ensure_match_results_table, get_conn
from server.app.core.llm import chat_json
from server.app.services.learning_resources import find_resources
from server.app.services.match_store import get_latest_match, save_match_result

MAX_SEEDS = 8  # 种子事项上限（控制 LLM 输入体积）
MAX_TITLE_LEN = 26
SOURCE_LABELS = {
    "report": "报告行动计划",
    "match": "匹配短板",
    "interview": "面试薄弱项",
    "explore": "探方向缺失技能",
}
SOURCE_LEGACY_LABELS = {
    "report": "报告行动计划",
    "match": "匹配短板",
    "weak": "面试薄弱项",
    "explore": "探方向缺失技能",
    "": "综合生成",
}


class MilestoneTask(BaseModel):
    """里程碑任务（LLM 细化输出）。"""

    seed_id: str = Field(default="", description="原样回填输入种子的 seed_id，用于来源对齐")
    阶段: str = Field(default="短期", description="短期 / 中期")
    标题: str = Field(default="", description="不超过 18 字的任务短标题，如 '补齐 MySQL 索引与慢查询'")
    事项: str = Field(description="任务完整说明（1-2 句，说清要做什么）")
    预计投入: str = Field(default="", description="展示文本，如 '约 20 小时 · 预计 4 周'")
    预计小时: float = Field(default=0, ge=0, description="预计总小时数（数值）")
    预计周数: float = Field(default=0, ge=0, description="预计持续周数（数值）")
    验收标准: str = Field(default="", description="旧版单字符串验收标准（兼容字段）")
    验收项: list[str] = Field(default_factory=list, description="2-4 条可逐条勾选的完成判据")
    资源起点: str = Field(default="", description="1 条学习资源起点（文档/路径/练习建议）")


class PlanDraft(BaseModel):
    """计划细化草稿。"""

    标题: str
    任务: list[MilestoneTask]


_BULLET_PREFIX = re.compile(r"^[\s□■•·\-*]+")


def _fmt_num(value: float) -> str:
    num = float(value or 0)
    return str(int(num)) if num.is_integer() else f"{num:.1f}"


def _parse_hours(text: str) -> float:
    """从自由文本抽取小时数（如 '约 20 小时' / '20h'）。"""
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match.group()) if match else 0.0


def _parse_weeks(text: str) -> float:
    """从自由文本抽取持续周数（'12 周 × 每周 6 小时' / '2 周内完成'）。"""
    raw = str(text or "")
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*[-—~到至]\s*(\d+(?:\.\d+)?)\s*周", raw)
    if range_match:
        return float(range_match.group(2))
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:周|weeks?)", raw, re.IGNORECASE)
    return float(match.group(1)) if match else 0.0


def _format_cost(hours: float, weeks: float, raw: str = "") -> str:
    if hours and hours > 0:
        text = f"约 {_fmt_num(hours)} 小时"
        if weeks and weeks > 0:
            text += f" · 预计 {_fmt_num(weeks)} 周"
        return text
    return str(raw or "").strip()


def derive_task_title(text: str) -> str:
    """从任务说明提炼短标题：冒号前短语 > 首个逗号前短语 > 截断。"""
    raw = str(text or "").strip()
    if not raw:
        return "未命名任务"
    for sep in ("：", ":"):
        if sep in raw:
            head = raw.split(sep, 1)[0].strip()
            if 2 <= len(head) <= MAX_TITLE_LEN:
                return head
            break
    for sep in ("，", ",", "；", ";", "（", "("):
        if sep in raw:
            head = raw.split(sep, 1)[0].strip()
            if len(head) >= 2:
                return head if len(head) <= MAX_TITLE_LEN else head[:MAX_TITLE_LEN].rstrip() + "…"
    return raw if len(raw) <= MAX_TITLE_LEN else raw[:MAX_TITLE_LEN].rstrip() + "…"


def parse_acceptance_items(text: str) -> list[str]:
    """把验收标准拆为逐条判据（兼容 □ 前缀、分号/换行分隔）。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    if "□" in raw:
        parts = raw.split("□")
    elif "\n" in raw:
        parts = raw.splitlines()
    elif "；" in raw:
        parts = raw.split("；")
    else:
        parts = raw.split(";")
    items: list[str] = []
    for part in parts:
        for line in part.splitlines():
            cleaned = _BULLET_PREFIX.sub("", line).strip().strip("；;。 ").strip()
            if cleaned:
                items.append(cleaned)
    return items


def scan_task_skills(profile_json: str, *texts: str) -> dict:
    """扫描任务文本，返回未掌握技能（可点亮）与已掌握技能（无需同步），确定性去重保序。"""
    try:
        profile = json.loads(profile_json or "{}")
    except (ValueError, TypeError):
        profile = {}
    try:
        from server.app.core.lexicon import get_matcher

        matcher = get_matcher()
        known = set(matcher.scan("；".join(profile.get("专业技能") or [])))
        tags: list[str] = []
        mastered: list[str] = []
        for text in texts:
            for skill in matcher.scan(str(text or "")):
                if skill in known:
                    if skill not in mastered:
                        mastered.append(skill)
                elif skill not in tags:
                    tags.append(skill)
        return {"tags": tags, "mastered": mastered}
    except Exception:  # noqa: BLE001 词典缺失时不阻断读取
        return {"tags": [], "mastered": []}


def skill_tags_for_text(profile_json: str, *texts: str) -> list[str]:
    """扫描任务文本，返回学生画像尚未掌握的标准技能（确定性、去重保序）。"""
    return scan_task_skills(profile_json, *texts)["tags"]


_OPTIONAL_HINTS = ("日语", "定向探索", "试做", "换岗", "兴趣", "证书", "乐器", "健身")
_JOB_HINTS = ("投递", "实习", "面试", "招聘", "求职", "offer")
_TECH_HINTS = (
    "sql", "mysql", "redis", "java", "python", "项目", "代码", "单元测试", "测试",
    "docker", "八股", "简历", "技能", "开发", "接口", "缓存", "数据库", "部署", "算法",
)


def _seed_priority(seed: dict) -> int:
    """种子优先级：0 技术/项目主线，1 求职动作，2 岗位特色门槛/探索类。"""
    text = f"{seed.get('事项', '')} {seed.get('依据', '')}".lower()
    if any(word in text for word in _OPTIONAL_HINTS):
        return 2
    if any(word in text for word in _TECH_HINTS):
        return 0
    if any(word in text for word in _JOB_HINTS):
        return 1
    return 2


def _source_item(source_type: str, ref_id: int = 0, time: str = "", label: str = "") -> dict:
    return {
        "type": source_type,
        "id": int(ref_id or 0),
        "time": str(time or ""),
        "label": label or SOURCE_LABELS.get(source_type, source_type),
    }


def _merge_sources(target: list[dict], *items: dict | None) -> None:
    seen = {(str(s.get("type") or ""), int(s.get("id") or 0)) for s in target}
    for item in items:
        if not item:
            continue
        key = (str(item.get("type") or ""), int(item.get("id") or 0))
        if key in seen:
            continue
        seen.add(key)
        target.append(item)


def _parse_sources(raw) -> list[dict]:
    if isinstance(raw, list):
        data = raw
    else:
        try:
            data = json.loads(raw or "[]")
        except (ValueError, TypeError):
            data = []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        source_type = str(item.get("type") or "").strip()
        if not source_type:
            continue
        out.append({
            "type": source_type,
            "id": int(item.get("id") or 0),
            "time": str(item.get("time") or ""),
            "label": str(item.get("label") or SOURCE_LABELS.get(source_type, source_type)),
        })
    return out


def _latest_report_plan_bundle(
    student_id: int, job_code: str | None = None
) -> tuple[list[dict], dict | None]:
    """最新报告的行动计划快照 + 报告来源元数据（按岗位过滤）。"""
    conn = get_conn()
    try:
        if job_code:
            row = conn.execute(
                "SELECT id, job_code, created_at, content_json FROM reports"
                " WHERE student_id = ? AND job_code = ? ORDER BY id DESC LIMIT 1",
                (student_id, job_code),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id, job_code, created_at, content_json FROM reports"
                " WHERE student_id = ? ORDER BY id DESC LIMIT 1",
                (student_id,),
            ).fetchone()
    finally:
        conn.close()
    if row is None:
        return [], None
    try:
        content = json.loads(row["content_json"])
    except (ValueError, TypeError):
        return [], None
    stages = content.get("行动计划") or []
    seeds = []
    for stage in stages:
        for act in stage.get("行动项") or []:
            seeds.append({
                "阶段": stage.get("阶段") or "短期",
                "事项": act.get("事项", ""),
                "依据": act.get("依据", ""),
            })
    if not seeds:
        return [], None
    meta = _source_item("report", row["id"], row["created_at"] or "")
    return seeds, meta


def _match_gap_seeds_bundle(student_id: int, job_code: str) -> tuple[list[dict], dict | None]:
    """无报告时的播种源：最新匹配记录的缺失技能 + 四维短板（含来源元数据）。"""
    latest = get_latest_match(student_id, job_code)
    if latest is None:
        return [], None
    skill = latest["result"].get("技能匹配", {})
    seeds = [
        {"阶段": "短期", "事项": f"补齐缺失技能：{s}"}
        for s in (skill.get("missing_skills") or [])[:MAX_SEEDS]
    ]
    for d in latest["result"].get("dimensions") or []:
        if d.get("得分", 100) < 55:
            seeds.append({"阶段": "中期", "事项": f"提升{d['维度']}维度（当前 {d['得分']} 分）"})
    if not seeds:
        return [], None
    meta = _source_item("match", latest.get("id") or 0, latest.get("created_at") or "")
    return seeds[:MAX_SEEDS], meta


def _weak_seeds(weak_skills: list[str], source_ref_id: int = 0) -> list[dict]:
    """面试演练薄弱技能（新：模拟面试评估 DB 持久化；旧：前端回填参数，措辞保持兼容）。"""
    return [
        {
            "阶段": "短期",
            "事项": f"面试演练薄弱项：{s}（重新练习回答并对照参考要点）",
            "依据": "",
            "source_type": "interview",
            "source_ref_id": int(source_ref_id or 0),
            "source_skill": str(s),
        }
        for s in weak_skills[:MAX_SEEDS]
    ]


def _extra_skill_seeds(extra_skills: list[str]) -> list[dict]:
    """探方向缺失技能直接并入计划（确定性，不依赖 LLM 播种）。"""
    return [
        {
            "阶段": "短期",
            "事项": f"补齐缺失技能：{s}",
            "依据": "",
            "source_type": "explore",
            "source_ref_id": 0,
            "source_skill": "",
        }
        for s in extra_skills[:MAX_SEEDS]
    ]


def _latest_interview_weak_skills(
    student_id: int, job_code: str | None
) -> tuple[list[str], dict | None]:
    """读取最近一次已完成模拟面试的薄弱技能与场次来源元数据。"""
    if not job_code:
        return [], None
    try:
        from server.app.services.interview import latest_weak_skills_with_meta

        skills, meta = latest_weak_skills_with_meta(student_id, job_code)
        if not meta:
            return [], None
        source = _source_item("interview", meta.get("id") or 0, meta.get("time") or "")
        return skills, source
    except Exception:  # noqa: BLE001 面试模块尚未启用/表不存在
        return [], None


def _seed_for_llm(seed: dict) -> dict:
    return {
        "阶段": seed.get("阶段") or "短期",
        "事项": seed.get("事项", ""),
        "依据": seed.get("依据", ""),
    }


def _with_seed_ids(seeds: list[dict]) -> list[dict]:
    """给每个种子附稳定编号，供 LLM 回填与落库来源对齐。"""
    out = []
    for i, seed in enumerate(seeds):
        item = _seed_for_llm(seed)
        item["seed_id"] = f"S{i + 1}"
        out.append(item)
    return out


def _fallback_task_from_seed(seed: dict) -> MilestoneTask:
    """LLM 漏掉某个种子时的确定性兜底任务（保留种子事项，不丢技能）。"""
    text = str(seed.get("事项") or "").strip() or "待细化任务"
    return MilestoneTask(
        阶段=seed.get("阶段") or "短期",
        标题=derive_task_title(text),
        事项=text,
    )


def _align_tasks_to_seeds(tasks: list, seeds: list[dict]) -> list[tuple]:
    """把 LLM 任务对齐到种子：优先 seed_id，其次事项文本，未覆盖种子补兜底任务。"""
    task_list = list(tasks or [])
    if not seeds:
        return [(t, None) for t in task_list]
    by_id = {f"S{i + 1}": seed for i, seed in enumerate(seeds)}
    used: set[str] = set()
    first_pass: list[tuple] = []
    any_valid_id = False
    for t in task_list:
        raw_id = str(getattr(t, "seed_id", "") or "").strip().upper()
        seed = by_id.get(raw_id) if raw_id and raw_id not in used else None
        if seed is not None:
            any_valid_id = True
            used.add(raw_id)
        first_pass.append((t, seed))
    if not any_valid_id and len(task_list) == len(seeds):
        # 未回填 seed_id 且数量一致：按原顺序对齐（兼容旧输出与测试假实现）
        return list(zip(task_list, seeds))
    aligned: list[tuple] = []
    for t, seed in first_pass:
        if seed is not None:
            aligned.append((t, seed))
            continue
        text = str(getattr(t, "事项", "") or "")
        matched: tuple[str, dict] | None = None
        for i, cand in enumerate(seeds):
            key = f"S{i + 1}"
            if key in used:
                continue
            seed_text = str(cand.get("事项") or "").strip()
            if seed_text and (seed_text in text or text in seed_text):
                matched = (key, cand)
                break
        if matched:
            used.add(matched[0])
            aligned.append((t, matched[1]))
        else:
            aligned.append((t, None))
    for i, seed in enumerate(seeds):
        key = f"S{i + 1}"
        if key not in used:
            aligned.append((_fallback_task_from_seed(seed), seed))
            used.add(key)
    return aligned


def _text_hits_skill(text: str, skill: str) -> bool:
    """任务文本是否命中技能名；ASCII 技能按词边界匹配，避免 SQL 命中 MySQL。"""
    raw = str(skill or "").strip().lower()
    if not raw:
        return False
    content = str(text or "").lower()
    if raw.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(raw)}(?![a-z0-9])", content) is not None
    return raw in content


def collect_seeds(
    student_id: int,
    job_code: str | None,
    weak_skills: list[str] | None,
    extra_skills: list[str] | None = None,
    interview_session_id: int | None = None,
) -> dict:
    """播种源收集：报告行动计划 > 匹配短板，并补充薄弱技能与探方向缺失技能。

    返回 seeds 同时保留来源元数据；sources 用于计划生成依据留痕。
    """
    seeds: list[dict] = []
    sources: list[dict] = []
    source_tags: list[str] = []
    source = ""

    report_seeds, report_meta = _latest_report_plan_bundle(student_id, job_code)
    if report_seeds:
        for item in report_seeds:
            seeds.append({
                **item,
                "source_type": "report",
                "source_ref_id": int(report_meta["id"]),
                "source_skill": "",
            })
        _merge_sources(sources, report_meta)
        source_tags.append("report")
        source = "report"
    elif job_code:
        match_seeds, match_meta = _match_gap_seeds_bundle(student_id, job_code)
        if match_seeds:
            for item in match_seeds:
                seeds.append({
                    **item,
                    "source_type": "match",
                    "source_ref_id": int(match_meta["id"]),
                    "source_skill": "",
                })
            _merge_sources(sources, match_meta)
            source_tags.append("match")
            source = "match"

    interview_meta: dict | None = None
    if interview_session_id:
        try:
            from server.app.services.interview import session_weak_skills

            info = session_weak_skills(int(interview_session_id), int(student_id))
        except Exception as exc:  # noqa: BLE001 面试归属/状态校验失败
            raise ValueError(str(exc)) from exc
        if job_code and info.get("job_code") and str(info["job_code"]) != str(job_code):
            raise ValueError("面试岗位与目标岗位不一致，无法加入该岗位计划")
        if not weak_skills:
            weak_skills = info.get("weak_skills") or []
        interview_meta = _source_item(
            "interview",
            info.get("session_id") or interview_session_id,
            info.get("time") or "",
        )
    elif not weak_skills:
        db_weak, interview_meta = _latest_interview_weak_skills(student_id, job_code)
        weak_skills = db_weak
    elif weak_skills:
        interview_meta = _source_item("interview", 0, "")

    if weak_skills:
        ref_id = int(interview_meta["id"]) if interview_meta else 0
        seeds.extend(_weak_seeds(weak_skills, ref_id))
        _merge_sources(sources, interview_meta)
        if "interview" not in source_tags:
            source_tags.append("interview")
        source = source or "weak"

    if extra_skills:
        seeds.extend(_extra_skill_seeds(extra_skills))
        _merge_sources(sources, _source_item("explore", 0, ""))
        if "explore" not in source_tags:
            source_tags.append("explore")
        source = source or "explore"

    seen: set[str] = set()
    deduped = []
    for s in seeds:
        if s["事项"] and s["事项"] not in seen:
            seen.add(s["事项"])
            deduped.append(s)
    # 优先级稳定排序：技术/项目主线在前，求职动作次之，岗位特色门槛/探索类靠后；
    # 存在主线任务时最多保留 1 条探索类种子，避免计划被低优先项占满
    ordered = sorted(deduped, key=_seed_priority)
    weak_items = [s for s in ordered if "面试演练薄弱项" in (s.get("事项") or "")]
    remaining = [s for s in ordered if s not in weak_items]
    main = [s for s in remaining if _seed_priority(s) < 2]
    optional = [s for s in remaining if _seed_priority(s) >= 2]
    if main and len(optional) > 1:
        optional = optional[:1]
    # 面试薄弱项优先占位，避免被报告/匹配种子截断
    return {
        "seeds": (weak_items + main + optional)[:MAX_SEEDS],
        "source": source,
        "sources": sources,
        "source_tags": source_tags,
    }


def _direction_doc_name(job_name: str) -> str:
    from server.app.services.kb_resources import DOC_NAMES, map_directions

    hits = map_directions([job_name or ""])
    for direction in hits:
        # map_directions 返回方向名，通过 DIRECTION_BUCKETS 取文档前缀
        from server.app.services.kb_resources import DIRECTION_BUCKETS as KB_BUCKETS
        prefix = KB_BUCKETS.get(direction, {}).get("doc_prefix", "")
        if prefix and prefix in DOC_NAMES:
            return DOC_NAMES[prefix]
    if any(k in (job_name or "") for k in ("算法", "人工智能", "大模型", "科研", "数据")):
        return DOC_NAMES.get("04", "算法与数据方向能力要求与成长路径")
    return DOC_NAMES.get("10", "职业规划方法论与动态调整")


def _sanitize_resource_start(resource: str, job_name: str) -> str:
    """避免 LLM 编造不存在的本地知识库文档名：含“知识库”但未命中真实文档名时替换为方向文档。"""
    from server.app.services.kb_resources import DOC_NAMES

    text = (resource or "").strip()
    doc_name = _direction_doc_name(job_name)
    if text and any(name in text for name in DOC_NAMES.values()):
        return text
    if "知识库" in text or not text:
        return f"知识库《{doc_name}》对应章节与练习路径"
    return text


def _refine(
    seeds: list[dict],
    weekly_hours: int,
    job_name: str,
    known_skills: list[str] | None = None,
    existing_experiences: list[str] | None = None,
) -> PlanDraft:
    """LLM 细化：种子事项 → 结构化里程碑任务（短标题 + 验收项 + 数值工时）。"""
    from server.app.services.kb_resources import DOC_NAMES

    schema = (
        '输出 JSON，schema：\n'
        '{"标题": str（简短方向名，如 "Java 后端方向成长计划"，不要附带小时数/来源）, \n'
        ' "任务": [{"seed_id": str（原样回填输入种子的 seed_id，如 "S1"，不得编造或遗漏）, '
        '"阶段": "短期"|"中期", '
        '"标题": str（不超过 18 字的任务短标题，如 "补齐 MySQL 索引与慢查询"）, '
        '"事项": str（保留种子事项语义，1-2 句完整说明，说清要做什么，不重复标题）, '
        '"预计投入": str（展示文本，如 "约 20 小时 · 预计 4 周"）, '
        '"预计小时": number（预计总小时数，按每周约 ' + str(weekly_hours) + ' 小时校准，宁低勿高）, '
        '"预计周数": number（预计持续周数，可为小数，最少 1）, '
        '"验收项": [str]（2-4 条可逐条勾选的完成判据，具体到"能做出什么"，不写"学习XX"这种模糊表述，不要带 □ 符号）, '
        '"资源起点": str（1 条简短学习资源起点，如知识库文档方向或练习路径）}]}'
        '（每个种子对应一个任务且 seed_id 必须原样回填，不新增不删除；岗位特色门槛类种子（如语言要求）保留但控制篇幅）'
    )
    prompt = (
        "## 输入数据\n"
        f"### 目标岗位\n{job_name or '未指定'}\n"
        f"### 每周可投入\n约 {weekly_hours} 小时\n"
        f"### 学生已掌握技能（避免安排重复入门任务）\n{json.dumps(known_skills or [], ensure_ascii=False)}\n"
        f"### 已有项目/实习经历（任务应在此基础上升级深化，而非从零重做）\n{json.dumps(existing_experiences or [], ensure_ascii=False)}\n"
        f"### 可引用的本地知识库文档（仅限以下名称，不得编造）\n{json.dumps(list(DOC_NAMES.values()), ensure_ascii=False)}\n"
        f"### 种子事项（逐条细化，不增删；每个任务必须回填对应 seed_id；依据仅作内容参考）\n"
        f"{json.dumps(seeds, ensure_ascii=False)}\n\n"
        f"## 输出要求\n{schema}"
    )
    system = (
        "你是学习规划教练，为大学生把求职差距事项细化为可验收的里程碑任务。要求：\n"
        "1. 标题短小可扫读（≤18 字），事项只保留必要说明，长清单拆进验收项。\n"
        "2. 验收项必须可逐条勾选（能做出什么/达到什么水平），2-4 条，不写模糊表述。\n"
        "3. 预计小时与预计周数按每周小时数校准，宁低勿高；界面以数值字段展示。\n"
        "4. 资源起点只给 1 条最直接的资源或练习路径，不写长段落；如引用本地知识库，只能使用输入中列出的文档名，不得编造题库或手册名。\n"
        "5. 若种子要求的内容学生已明显掌握或已在既有项目中完成，把任务升级为进阶练习"
        "（性能优化、重构、测试覆盖、上线部署等），不要安排从零重学同一内容。\n"
        "6. 每个任务必须原样回填输入种子的 seed_id，不得遗漏、重复或编造。\n"
        "7. 语言为简体中文；只输出符合 schema 的 JSON 对象。"
    )
    draft, _ = chat_json(prompt, PlanDraft, system=system, temperature=0.2, thinking=False, cache=True)
    return draft


def _profile_context(profile: dict) -> tuple[list[str], list[str]]:
    """从画像提取已掌握技能与项目/实习经历，供 LLM 细化任务时参考。"""
    from server.app.core.lexicon import get_matcher

    profile_text = "；".join(
        list(profile.get("专业技能") or [])
        + list(profile.get("项目经历") or [])
        + list(profile.get("实习经历") or [])
    )
    known_skills = get_matcher().scan(profile_text)[:25]
    existing_experiences = [
        str(x)[:80]
        for x in (profile.get("项目经历") or [])[:5] + (profile.get("实习经历") or [])[:3]
    ]
    return known_skills, existing_experiences


def _task_fields_from_draft(t, job_name: str, profile_json: str) -> dict:
    """把 LLM 任务草稿转成入库字段（含技能标签）。"""
    title = (getattr(t, "标题", "") or "").strip() or derive_task_title(t.事项)
    acceptance_items = list(getattr(t, "验收项", []) or [])
    if not acceptance_items:
        acceptance_items = parse_acceptance_items(getattr(t, "验收标准", ""))
    acceptance_text = (getattr(t, "验收标准", "") or "").strip() or "；".join(acceptance_items)
    raw_cost = (getattr(t, "预计投入", "") or "").strip()
    hours = float(getattr(t, "预计小时", 0) or 0) or _parse_hours(raw_cost)
    weeks = float(getattr(t, "预计周数", 0) or 0) or _parse_weeks(raw_cost)
    cost_text = raw_cost or _format_cost(hours, weeks)
    resource_start = _sanitize_resource_start(getattr(t, "资源起点", ""), job_name)
    tags = skill_tags_for_text(
        profile_json, t.事项, title, "；".join(acceptance_items), resource_start
    )
    return {
        "阶段": getattr(t, "阶段", "短期") or "短期",
        "事项": t.事项,
        "title": title,
        "cost_text": cost_text,
        "hours": hours,
        "weeks": weeks,
        "acceptance_text": acceptance_text,
        "acceptance_items": acceptance_items,
        "resource_start": resource_start,
        "tags": tags,
    }


def _source_suffix(source_tags: list[str], legacy_source: str = "") -> str:
    labels: list[str] = []
    for tag in source_tags or []:
        label = SOURCE_LABELS.get(tag)
        if label and label not in labels:
            labels.append(label)
    if not labels:
        label = SOURCE_LEGACY_LABELS.get(legacy_source or "", "")
        if label:
            labels.append(label)
    return "、".join(labels) or "综合生成"


def create_plan(
    student_id: int,
    job_code: str | None,
    weekly_hours: int,
    weak_skills: list[str] | None = None,
    extra_skills: list[str] | None = None,
    interview_session_id: int | None = None,
) -> dict:
    """生成学习计划：播种 → LLM 细化 → 落库（含种子来源留痕）。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, profile_json FROM students WHERE id = ?", (student_id,)).fetchone()
        if row is None:
            raise ValueError(f"学生画像不存在：{student_id}")
        job_name = ""
        if job_code:
            jrow = conn.execute("SELECT 职位名称 FROM jobs WHERE 职位编码 = ?", (job_code,)).fetchone()
            job_name = jrow["职位名称"] if jrow else ""
    finally:
        conn.close()

    bundle = collect_seeds(
        student_id, job_code, weak_skills, extra_skills, interview_session_id
    )
    if not bundle["seeds"]:
        raise ValueError("无可用播种源（无报告行动计划、无匹配短板、无薄弱技能/缺失技能），请先完成匹配或生成报告")

    profile = {}
    try:
        profile = json.loads(row["profile_json"] or "{}")
    except (ValueError, TypeError):
        profile = {}
    known_skills, existing_experiences = _profile_context(profile)
    seed_list = bundle["seeds"]
    llm_seeds = _with_seed_ids(seed_list)
    draft = _refine(llm_seeds, weekly_hours, job_name, known_skills, existing_experiences)
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        srow = conn.execute("SELECT profile_json FROM students WHERE id = ?", (student_id,)).fetchone()
        profile_json = (srow["profile_json"] if srow else "") or "{}"
        # 同一学生同一岗位只保留一份当前计划：旧计划归档为历史，不再参与同步与复测
        conn.execute(
            "UPDATE learning_plans SET status = 'archived', archived_at = datetime('now', 'localtime'),"
            " updated_at = datetime('now', 'localtime')"
            " WHERE student_id = ? AND COALESCE(job_code, '') = ? AND status = 'active'",
            (student_id, job_code or ""),
        )
        based_on = last_profile_updated(student_id)
        sources_json = json.dumps(bundle.get("sources") or [], ensure_ascii=False)
        cur = conn.execute(
            "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours, based_on_profile_at, seed_sources)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (student_id, job_code or "", draft.标题, weekly_hours, based_on, sources_json),
        )
        plan_id = int(cur.lastrowid)
        primary_type = (bundle.get("source_tags") or [""])[0]
        if primary_type == "weak":
            primary_type = "interview"
        for i, (t, seed) in enumerate(_align_tasks_to_seeds(draft.任务, seed_list)):
            fields = _task_fields_from_draft(t, job_name, profile_json)
            seed = seed or {}
            source_type = str(seed.get("source_type") or primary_type or "")
            if source_type == "weak":
                source_type = "interview"
            source_ref_id = int(seed.get("source_ref_id") or 0)
            source_skill = str(seed.get("source_skill") or "")
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, title, 预计投入, estimated_hours,"
                " estimated_weeks, 验收标准, acceptance_items, 资源起点, sort, skill_tags,"
                " source_type, source_ref_id, source_skill) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plan_id, fields["阶段"], fields["事项"], fields["title"], fields["cost_text"],
                    fields["hours"], fields["weeks"], fields["acceptance_text"],
                    json.dumps(fields["acceptance_items"], ensure_ascii=False),
                    fields["resource_start"], i, json.dumps(fields["tags"], ensure_ascii=False),
                    source_type, source_ref_id, source_skill,
                ),
            )
        # 种子来源留痕（审计）：追加到标题
        suffix = _source_suffix(bundle.get("source_tags") or [], bundle.get("source") or "")
        conn.execute(
            "UPDATE learning_plans SET title = ? WHERE id = ?",
            (f"{draft.标题}（来自{suffix}）", plan_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def regenerate_plan(
    plan_id: int,
    weekly_hours: int | None = None,
    interview_session_id: int | None = None,
) -> dict:
    """按原计划 ID 重新生成：沿用原计划的学生与岗位，同岗位当前计划自动归档。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        prow = conn.execute(
            "SELECT id, student_id, job_code, weekly_hours, status FROM learning_plans WHERE id = ?",
            (int(plan_id),),
        ).fetchone()
    finally:
        conn.close()
    if prow is None:
        raise ValueError(f"学习计划不存在：{plan_id}")
    if (prow["status"] or "") == "archived":
        raise ValueError("旧计划只能查看，不能重新生成")
    try:
        hours = int(weekly_hours if weekly_hours is not None else (prow["weekly_hours"] or 10))
    except (TypeError, ValueError):
        raise ValueError("每周可投入小时数必须是整数") from None
    if hours < 1 or hours > 40:
        raise ValueError("每周可投入小时数需在 1-40 之间")
    return create_plan(
        int(prow["student_id"]),
        prow["job_code"] or None,
        hours,
        None,
        None,
        interview_session_id,
    )


def append_interview_tasks(
    plan_id: int,
    interview_session_id: int,
    weak_skills: list[str] | None = None,
) -> dict:
    """把指定场次面试的薄弱技能追加到当前计划（不归档、不丢进度、去重幂等）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        prow = conn.execute(
            "SELECT id, student_id, job_code, title, weekly_hours, status, seed_sources"
            " FROM learning_plans WHERE id = ?",
            (plan_id,),
        ).fetchone()
    finally:
        conn.close()
    if prow is None:
        raise ValueError(f"学习计划不存在：{plan_id}")
    if (prow["status"] or "") == "archived":
        raise ValueError("旧计划只能查看，不能追加任务")
    student_id = int(prow["student_id"])
    job_code = prow["job_code"] or ""
    weekly_hours = int(prow["weekly_hours"] or 10)

    try:
        from server.app.services.interview import session_weak_skills

        info = session_weak_skills(int(interview_session_id), student_id)
    except Exception as exc:  # noqa: BLE001 面试不存在/不属于当前学生/未完成评估
        raise ValueError(str(exc)) from exc
    if job_code and info.get("job_code") and str(info["job_code"]) != str(job_code):
        raise ValueError("面试岗位与学习计划岗位不一致，无法追加")

    raw_skills = weak_skills if weak_skills is not None else info.get("weak_skills") or []
    skills: list[str] = []
    seen_skill: set[str] = set()
    for item in raw_skills:
        skill = str(item or "").strip()
        key = skill.casefold()
        if skill and key not in seen_skill:
            seen_skill.add(key)
            skills.append(skill)
    if not skills:
        raise ValueError("本次面试未识别到标准薄弱技能，无法追加任务")

    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        rows = conn.execute(
            "SELECT id, 阶段, 事项, title, source_type, source_skill"
            " FROM learning_tasks WHERE plan_id = ?",
            (plan_id,),
        ).fetchall()
        existing_skill = {
            str(r["source_skill"] or "").strip().casefold()
            for r in rows
            if (r["source_type"] or "") == "interview" and str(r["source_skill"] or "").strip()
        }
        # 兼容迁移前生成的任务：标题/事项含“面试”且含技能名，视为已覆盖该薄弱技能
        for r in rows:
            text = f"{r['title'] or ''} {r['事项'] or ''}"
            for skill in skills:
                if f"面试演练薄弱项：{skill}" in text or (
                    "面试" in text and _text_hits_skill(text, skill)
                ):
                    existing_skill.add(skill.casefold())
        to_add: list[str] = []
        skipped: list[str] = []
        for skill in skills:
            if skill.casefold() in existing_skill:
                skipped.append(skill)
            else:
                to_add.append(skill)
        srow = conn.execute(
            "SELECT profile_json FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        profile_json = (srow["profile_json"] if srow else "") or "{}"
        job_name = ""
        if job_code:
            jrow = conn.execute(
                "SELECT 职位名称 FROM jobs WHERE 职位编码 = ?", (job_code,)
            ).fetchone()
            job_name = jrow["职位名称"] if jrow else ""
    finally:
        conn.close()

    added_skills: list[str] = []
    tasks_added = 0
    if to_add:
        try:
            profile = json.loads(profile_json or "{}")
        except (ValueError, TypeError):
            profile = {}
        known_skills, existing_experiences = _profile_context(profile)
        seeds = _weak_seeds(to_add, int(interview_session_id))
        draft = _refine(
            _with_seed_ids(seeds),
            weekly_hours,
            job_name,
            known_skills,
            existing_experiences,
        )
        if not draft.任务:
            raise ValueError("未能生成面试薄弱项任务，请稍后重试")
        aligned = [
            (t, seed)
            for t, seed in _align_tasks_to_seeds(draft.任务, seeds)
            if seed is not None
        ]
        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            max_row = conn.execute(
                "SELECT MAX(sort) AS m FROM learning_tasks WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            next_sort = int(max_row["m"]) + 1 if max_row and max_row["m"] is not None else 0
            for t, seed in aligned:
                fields = _task_fields_from_draft(t, job_name, profile_json)
                conn.execute(
                    "INSERT INTO learning_tasks (plan_id, 阶段, 事项, title, 预计投入, estimated_hours,"
                    " estimated_weeks, 验收标准, acceptance_items, 资源起点, sort, skill_tags,"
                    " source_type, source_ref_id, source_skill) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        plan_id, fields["阶段"], fields["事项"], fields["title"], fields["cost_text"],
                        fields["hours"], fields["weeks"], fields["acceptance_text"],
                        json.dumps(fields["acceptance_items"], ensure_ascii=False),
                        fields["resource_start"], next_sort, json.dumps(fields["tags"], ensure_ascii=False),
                        "interview", int(interview_session_id), seed.get("source_skill", ""),
                    ),
                )
                next_sort += 1
                tasks_added += 1
                added_skills.append(seed.get("source_skill", ""))
            sources = _parse_sources(prow["seed_sources"])
            _merge_sources(
                sources,
                _source_item("interview", interview_session_id, info.get("time") or ""),
            )
            conn.execute(
                "UPDATE learning_plans SET seed_sources = ?,"
                " updated_at = datetime('now', 'localtime') WHERE id = ?",
                (json.dumps(sources, ensure_ascii=False), plan_id),
            )
            conn.commit()
        finally:
            conn.close()
    return {
        "plan": get_plan(plan_id),
        "added_skills": added_skills,
        "skipped_skills": skipped,
        "tasks_added": tasks_added,
    }


def _source_updates(
    student_id: int,
    job_code: str | None,
    sources: list[dict],
    plan_created_at: str,
) -> dict:
    """判断计划生成后是否出现更新的同岗位报告或已完成面试评估。"""
    conn = get_conn()
    try:
        if job_code:
            report = conn.execute(
                "SELECT id, title, created_at FROM reports"
                " WHERE student_id = ? AND job_code = ? ORDER BY id DESC LIMIT 1",
                (student_id, job_code),
            ).fetchone()
        else:
            report = conn.execute(
                "SELECT id, title, created_at FROM reports"
                " WHERE student_id = ? ORDER BY id DESC LIMIT 1",
                (student_id,),
            ).fetchone()
    finally:
        conn.close()

    newer_report = None
    if report:
        report_sources = [s for s in sources if s.get("type") == "report"]
        report_ids = {int(s.get("id") or 0) for s in report_sources}
        baseline = max(
            [s.get("time") or "" for s in report_sources] + [plan_created_at or ""]
        )
        if int(report["id"]) not in report_ids and (report["created_at"] or "") > baseline:
            newer_report = {
                "id": int(report["id"]),
                "title": report["title"] or "",
                "time": report["created_at"] or "",
            }

    newer_interview = None
    try:
        from server.app.services.interview import latest_weak_skills_with_meta

        skills, meta = latest_weak_skills_with_meta(student_id, job_code)
        if meta:
            interview_sources = [s for s in sources if s.get("type") == "interview"]
            interview_ids = {int(s.get("id") or 0) for s in interview_sources}
            baseline = max(
                [s.get("time") or "" for s in interview_sources] + [plan_created_at or ""]
            )
            if int(meta.get("id") or 0) not in interview_ids and (meta.get("time") or "") > baseline:
                newer_interview = {
                    "id": int(meta.get("id") or 0),
                    "time": meta.get("time") or "",
                    "weak_skills": skills,
                }
    except Exception:  # noqa: BLE001 面试表不存在等不影响计划读取
        pass
    return {"newer_report": newer_report, "newer_interview": newer_interview}


def get_plan(plan_id: int) -> dict | None:
    """计划详情（含任务列表与进度统计）；老任务字段按正文兜底派生，空技能标签按词表回填。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        prow = conn.execute(
            "SELECT id, student_id, job_code, title, weekly_hours, status, based_on_profile_at,"
            " seed_sources, archived_at, created_at, updated_at FROM learning_plans WHERE id = ?",
            (plan_id,),
        ).fetchone()
        if prow is None:
            return None
        srow = conn.execute(
            "SELECT profile_json FROM students WHERE id = ?", (prow["student_id"],)
        ).fetchone()
        profile_json = (srow["profile_json"] if srow else "") or "{}"
        rows = conn.execute(
            "SELECT id, 阶段, 事项, title, 预计投入, estimated_hours, estimated_weeks,"
            " 验收标准, acceptance_items, 资源起点, status, sort, skill_tags, synced_at,"
            " source_type, source_ref_id, source_skill "
            "FROM learning_tasks WHERE plan_id = ? ORDER BY sort, id",
            (plan_id,),
        ).fetchall()
        tasks = []
        for row in rows:
            t = dict(row)
            try:
                tags = json.loads(t.get("skill_tags") or "[]")
                if not isinstance(tags, list):
                    tags = []
            except json.JSONDecodeError:
                tags = []
            try:
                items = json.loads(t.get("acceptance_items") or "[]")
                if not isinstance(items, list):
                    items = []
            except json.JSONDecodeError:
                items = []
            if not items:
                items = parse_acceptance_items(t.get("验收标准", ""))
            title = (t.get("title") or "").strip() or derive_task_title(t.get("事项", ""))
            hours = float(t.get("estimated_hours") or 0) or _parse_hours(t.get("预计投入", ""))
            weeks = float(t.get("estimated_weeks") or 0) or _parse_weeks(t.get("预计投入", ""))
            cost_text = (t.get("预计投入") or "").strip() or _format_cost(hours, weeks)
            # 存量计划回填技能标签：空标签时按词表扫描并落库，让"点亮→同步画像"链路可走通
            scan = scan_task_skills(
                profile_json, t.get("事项", ""), title, "；".join(items), t.get("资源起点", "")
            )
            if not tags:
                tags = scan["tags"]
                if tags:
                    conn.execute(
                        "UPDATE learning_tasks SET skill_tags = ? WHERE id = ?",
                        (json.dumps(tags, ensure_ascii=False), t["id"]),
                    )
            if tags:
                sync_hint = ""
            elif scan["mastered"]:
                sync_hint = "已掌握，画像已有"
            else:
                sync_hint = "不涉及技能掌握"
            resource_text = " ".join([
                title,
                t.get("事项", ""),
                "；".join(items),
                t.get("资源起点", ""),
            ])
            tasks.append({
                **t,
                "标题": title,
                "预计投入": cost_text,
                "预计小时": round(hours, 2),
                "预计周数": round(weeks, 2),
                "验收项": items,
                "skill_tags": tags,
                "已掌握技能": scan["mastered"],
                "技能同步提示": sync_hint,
                "学习资源": find_resources(resource_text, tags),
            })
        if any(t.get("skill_tags") for t in tasks):
            conn.commit()
    finally:
        conn.close()
    done = sum(1 for t in tasks if t["status"] == "done")
    profile_updated_at = last_profile_updated(prow["student_id"])
    stale = bool(
        prow["status"] == "active"
        and prow["based_on_profile_at"]
        and profile_updated_at
        and profile_updated_at > prow["based_on_profile_at"]
    )
    sources = _parse_sources(prow["seed_sources"])
    return {
        **dict(prow),
        "seed_sources": sources,
        "source_updates": _source_updates(
            int(prow["student_id"]),
            prow["job_code"] or "",
            sources,
            prow["created_at"] or "",
        ),
        "任务": tasks,
        "进度": {"总数": len(tasks), "完成": done},
        "profile_updated_at": profile_updated_at,
        "stale": stale,
    }


def list_plans(student_id: int) -> list[dict]:
    """学生全部计划（摘要 + 进度 + 待同步技能数）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        plans = [dict(r) for r in conn.execute(
            "SELECT id, student_id, job_code, title, weekly_hours, status, based_on_profile_at,"
            " seed_sources, archived_at, created_at FROM learning_plans WHERE student_id = ?"
            " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id DESC",
            (student_id,),
        ).fetchall()]
        profile_updated_at = last_profile_updated(student_id)
        srow = conn.execute("SELECT profile_json FROM students WHERE id = ?", (student_id,)).fetchone()
        profile_json = (srow["profile_json"] if srow else "") or "{}"
        for p in plans:
            row = conn.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) AS done"
                " FROM learning_tasks WHERE plan_id = ?",
                (p["id"],),
            ).fetchone()
            pending = 0
            if p["status"] != "archived":
                pending_rows = conn.execute(
                    "SELECT skill_tags, 事项, title, 验收标准, acceptance_items, 资源起点"
                    " FROM learning_tasks"
                    " WHERE plan_id = ? AND status = 'done' AND skill_tags != '[]' AND synced_at = ''",
                    (p["id"],),
                ).fetchall()
                for pr in pending_rows:
                    try:
                        tags = json.loads(pr["skill_tags"] or "[]")
                    except ValueError:
                        tags = []
                    if not tags:
                        continue
                    try:
                        items = json.loads(pr["acceptance_items"] or "[]")
                    except ValueError:
                        items = []
                    scan = scan_task_skills(
                        profile_json,
                        pr["事项"] or "",
                        pr["title"] or derive_task_title(pr["事项"] or ""),
                        "；".join(items) if isinstance(items, list) else (pr["验收标准"] or ""),
                        pr["资源起点"] or "",
                    )
                    mastered = set(scan["mastered"])
                    if any(tag not in mastered for tag in tags):
                        pending += 1
            p["进度"] = {"总数": row["total"], "完成": row["done"] or 0}
            p["待同步技能"] = pending
            p["profile_updated_at"] = profile_updated_at
            p["stale"] = bool(
                p["status"] == "active"
                and p["based_on_profile_at"]
                and profile_updated_at
                and profile_updated_at > p["based_on_profile_at"]
            )
            p["seed_sources"] = _parse_sources(p.get("seed_sources"))
            p["source_updates"] = _source_updates(
                student_id,
                p.get("job_code") or "",
                p["seed_sources"],
                p.get("created_at") or "",
            )
    finally:
        conn.close()
    return plans


def update_task_status(plan_id: int, task_id: int, status: str) -> dict | None:
    """勾选/取消任务（pending/done）。"""
    if status not in ("pending", "done"):
        raise ValueError(f"非法任务状态：{status}")
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        cur = conn.execute(
            "UPDATE learning_tasks SET status = ? WHERE id = ? AND plan_id = ?",
            (status, task_id, plan_id),
        )
        if cur.rowcount == 0:
            return None
        conn.execute(
            "UPDATE learning_plans SET updated_at = datetime('now', 'localtime') WHERE id = ?",
            (plan_id,),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def update_plan_fields(plan_id: int, payload: dict) -> dict | None:
    """编辑计划设置：标题 / 每周可投入小时数。"""
    fields: dict = {}
    if payload.get("title") is not None:
        title = str(payload["title"]).strip()
        if title:
            fields["title"] = title[:60]
    if payload.get("weekly_hours") is not None:
        try:
            hours = int(payload["weekly_hours"])
        except (TypeError, ValueError):
            raise ValueError("每周可投入小时数必须是整数")
        if hours < 1 or hours > 40:
            raise ValueError("每周可投入小时数需在 1-40 之间")
        fields["weekly_hours"] = hours
    if not fields:
        raise ValueError("未提供要修改的计划字段")
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        sets = ", ".join(f"{k} = ?" for k in fields)
        cur = conn.execute(
            f"UPDATE learning_plans SET {sets}, updated_at = datetime('now', 'localtime') WHERE id = ?",
            (*fields.values(), plan_id),
        )
        if cur.rowcount == 0:
            return None
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def update_task_fields(plan_id: int, task_id: int, payload: dict) -> dict | None:
    """编辑任务字段（标题/事项/阶段/工时/验收项/资源起点），并重算未同步任务的技能标签。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute(
            "SELECT t.*, p.student_id FROM learning_tasks t JOIN learning_plans p ON p.id = t.plan_id"
            " WHERE t.id = ? AND t.plan_id = ?",
            (task_id, plan_id),
        ).fetchone()
        if row is None:
            return None
        profile_row = conn.execute(
            "SELECT profile_json FROM students WHERE id = ?", (row["student_id"],)
        ).fetchone()
        profile_json = (profile_row["profile_json"] if profile_row else "") or "{}"
        fields: dict = {}
        for key in ("阶段", "事项", "title", "预计投入", "验收标准", "资源起点"):
            if payload.get(key) is not None:
                val = str(payload[key]).strip()
                if key == "事项" and not val:
                    raise ValueError("任务事项不能为空")
                if key == "title" and not val:
                    raise ValueError("任务标题不能为空")
                fields[key] = val
        if payload.get("estimated_hours") is not None:
            try:
                fields["estimated_hours"] = max(0.0, float(payload["estimated_hours"]))
            except (TypeError, ValueError):
                raise ValueError("预计小时数格式不正确")
        if payload.get("estimated_weeks") is not None:
            try:
                fields["estimated_weeks"] = max(0.0, float(payload["estimated_weeks"]))
            except (TypeError, ValueError):
                raise ValueError("预计周数格式不正确")
        if payload.get("验收项") is not None:
            items = [str(x).strip() for x in payload["验收项"] if str(x).strip()]
            fields["acceptance_items"] = json.dumps(items, ensure_ascii=False)
            fields["验收标准"] = "；".join(items)
        if ("estimated_hours" in fields or "estimated_weeks" in fields) and "预计投入" not in fields:
            hours = fields.get("estimated_hours", float(row["estimated_hours"] or 0))
            weeks = fields.get("estimated_weeks", float(row["estimated_weeks"] or 0))
            fields["预计投入"] = _format_cost(hours, weeks)
        if not fields:
            raise ValueError("未提供要修改的任务字段")
        # 未同步任务：按最新内容重算技能标签；已同步任务保留原技能标签，避免破坏画像依据
        if not row["synced_at"]:
            title = fields.get("title", row["title"] or "") or derive_task_title(fields.get("事项", row["事项"] or ""))
            acceptance = fields.get("验收标准", row["验收标准"] or "")
            tags = skill_tags_for_text(
                profile_json,
                fields.get("事项", row["事项"] or ""),
                title,
                acceptance,
                fields.get("资源起点", row["资源起点"] or ""),
            )
            fields["skill_tags"] = json.dumps(tags, ensure_ascii=False)
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(
            f"UPDATE learning_tasks SET {sets} WHERE id = ? AND plan_id = ?",
            (*fields.values(), task_id, plan_id),
        )
        conn.execute(
            "UPDATE learning_plans SET updated_at = datetime('now', 'localtime') WHERE id = ?",
            (plan_id,),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def _refresh_match_after_sync(student_id: int, job_code: str) -> dict:
    """画像新增技能后按原匹配权重重算当前岗位匹配，并落一条新的匹配历史。"""
    from server.app.services.matching import run_match

    latest = get_latest_match(student_id, job_code)
    weights = latest["weights"] if latest else None
    result = run_match(student_id, job_code, weights)
    conn = get_conn()
    try:
        record_id = save_match_result(conn, student_id, job_code, "single", result)
    finally:
        conn.close()
    skill = result.get("技能匹配") or {}
    return {
        "id": record_id,
        "job_code": job_code,
        "职位名称": result.get("职位名称", ""),
        "previous_total": latest["total"] if latest else None,
        "总分": result.get("总分"),
        "匹配等级": result.get("匹配等级", ""),
        "matched_skills": skill.get("matched_skills", []),
        "missing_skills": skill.get("missing_skills", []),
    }


def sync_task_to_profile(task_id: int, plan_id: int | None = None) -> dict:
    """任务完成事实同步学生画像（D5）：确认式确定性增量更新，无 LLM。

    - 只有真正新增技能时才存档旧画像（避免技能已存在时产生重复历史）
    - 专业技能追加"技能名：计划确认掌握"——依据=任务验收记录
    - 完整度确定性重算（compute_completeness 纯函数）；五维/竞争力不自动改
    - 画像新增技能后自动重算当前计划岗位匹配并落库，便于直接查看能力变化
    - 口径：同步不可逆（事实已发生），取消勾选不回滚画像
    - plan_id 非空时校验任务确实属于该计划（API 路径防跨计划越权）
    """
    conn = get_conn()
    student_id = 0
    plan_job_code = ""
    try:
        ensure_learning_tables(conn)
        sql = (
            "SELECT t.id, t.事项, t.skill_tags, t.status, t.synced_at, p.student_id, p.id AS plan_id,"
            " p.title AS plan_title, p.status AS plan_status, p.job_code AS plan_job_code"
            " FROM learning_tasks t JOIN learning_plans p ON p.id = t.plan_id"
            " WHERE t.id = ?"
        )
        params: list = [task_id]
        if plan_id is not None:
            sql += " AND t.plan_id = ?"
            params.append(int(plan_id))
        trow = conn.execute(sql, tuple(params)).fetchone()
        if trow is None:
            raise ValueError(f"任务不存在：{task_id}")
        if trow["plan_status"] == "archived":
            raise ValueError("旧计划只能查看，不能把任务技能记入画像")
        if trow["status"] != "done":
            raise ValueError("任务尚未勾选完成，不能同步画像")
        if trow["synced_at"]:
            raise ValueError("该任务已同步过画像，无需重复同步")
        tags = json.loads(trow["skill_tags"] or "[]")
        if not tags:
            raise ValueError("该任务未映射技能，无需同步画像")
        student_id = int(trow["student_id"])
        plan_job_code = str(trow["plan_job_code"] or "")
        srow = conn.execute(
            "SELECT name, profile_json, completeness, competitiveness FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()
        if srow is None:
            raise ValueError(f"学生画像不存在：{student_id}")
        profile = json.loads(srow["profile_json"])
        skills: list[str] = list(profile.get("专业技能") or [])
        evidence: list[str] = list(profile.get("画像依据") or [])
        added = []
        for sk in tags:
            if any(s.split("：", 1)[0] == sk for s in skills):
                continue  # 画像已有该技能，仅标记任务已同步
            skills.append(f"{sk}：计划确认掌握")
            added.append(sk)
        completeness = srow["completeness"]
        if added:
            # 旧画像先存档（同步前状态），并记录来源，便于区分重传与计划同步
            archive_profile(
                student_id, srow["profile_json"], srow["completeness"], srow["competitiveness"],
                source="plan_sync", plan_id=int(trow["plan_id"] or 0),
            )
            # 同一任务的验收依据合并为一条，并截断过长任务标题，避免画像依据被重复长文本刷屏
            raw_title = str(trow["事项"] or "").strip()
            short_title = raw_title if len(raw_title) <= 28 else raw_title[:28] + "…"
            raw_plan = str(trow["plan_title"] or "").strip()
            short_plan = raw_plan if len(raw_plan) <= 24 else raw_plan[:24] + "…"
            prefix = (
                f"成长计划《{short_plan}》任务《{short_title}》"
                if short_plan else f"成长计划任务《{short_title}》"
            )
            evidence.append(
                f"{prefix}验收完成，确认掌握技能：{'、'.join(added)}"
            )
            profile["专业技能"] = skills
            profile["画像依据"] = evidence
            try:
                from server.app.models.student import StudentExtraction
                from server.app.services.students import compute_completeness

                completeness = compute_completeness(StudentExtraction.model_validate(profile))
            except Exception:  # noqa: BLE001 结构不全时保留原完整度（口径诚实）
                pass
            conn.execute(
                "UPDATE students SET profile_json = ?, completeness = ? WHERE id = ?",
                (json.dumps(profile, ensure_ascii=False), completeness, student_id),
            )
            # 本计划自身同步产生的画像更新不应让计划立刻被判为“基于旧画像”
            conn.execute(
                "UPDATE learning_plans SET based_on_profile_at = COALESCE("
                " (SELECT MAX(archived_at) FROM profile_history WHERE student_id = ?),"
                " based_on_profile_at) WHERE id = ?",
                (student_id, int(trow["plan_id"] or 0)),
            )
        conn.execute(
            "UPDATE learning_tasks SET synced_at = datetime('now', 'localtime') WHERE id = ?",
            (task_id,),
        )
        conn.commit()
    finally:
        conn.close()
    base_tip = "画像已更新" if added else "画像中已包含这些技能，未重复写入"
    match_info = None
    match_updated = False
    match_error = ""
    if added and plan_job_code:
        try:
            match_info = _refresh_match_after_sync(student_id, plan_job_code)
            match_updated = True
        except Exception as exc:  # noqa: BLE001 匹配刷新失败不阻断画像同步
            match_error = str(exc)[:160]
    if match_updated and match_info:
        prev = match_info.get("previous_total")
        delta = f"{prev} → {match_info.get('总分')}" if prev is not None else f"{match_info.get('总分')}"
        tip = f"{base_tip}；当前岗位匹配已更新：{delta}（{match_info.get('匹配等级', '')}）"
    elif match_error:
        tip = f"{base_tip}；当前岗位匹配更新失败，可稍后重新匹配"
    elif added and not plan_job_code:
        tip = f"{base_tip}；当前计划未关联岗位，未更新匹配结果"
    else:
        tip = base_tip
    return {
        "student_id": student_id,
        "synced_skills": added,
        "skipped_existing": [sk for sk in json.loads(trow["skill_tags"] or "[]") if sk not in added],
        "match_updated": match_updated,
        "match": match_info,
        "match_error": match_error,
        "提示": tip,
    }


def _skill_name_key(item: str) -> str:
    """技能名归一：取冒号前技能名，去空白并小写，用于跨来源匹配。"""
    return str(item or "").split("：", 1)[0].split(":", 1)[0].strip().lower()


def _prune_skill_evidence(evidence: list, skill_key: str) -> list:
    """从画像依据中移除计划同步生成的该技能记录；多技能行只去掉该技能，空行丢弃。"""
    markers = ("确认掌握技能：", "已同步技能保留：")
    pruned: list = []
    for line in evidence:
        text = str(line)
        changed = False
        for marker in markers:
            idx = text.find(marker)
            if idx < 0:
                continue
            head = text[: idx + len(marker)]
            tail = text[idx + len(marker):]
            parts = [p.strip() for p in re.split(r"[、,，]", tail) if p.strip()]
            kept = [p for p in parts if _skill_name_key(p) != skill_key]
            if len(kept) != len(parts):
                changed = True
                text = (head + "、".join(kept)) if kept else ""
            break
        if changed and not text.strip():
            continue
        pruned.append(text if changed else line)
    return pruned


def remove_profile_skill(student_id: int, skill: str) -> dict:
    """从画像定向移除技能（成长计划同步的逆操作）：确认式确定性更新，无 LLM。

    - 只移除匹配技能名的画像技能条目，并清理计划同步生成的对应画像依据
    - 旧画像存档 profile_history（source=skill_remove）
    - 关联计划中已同步该技能的任务恢复未记入（synced_at 清空），可重新记入
    - 完整度确定性重算；五维强度/竞争力不变
    - 有可用目标岗位时自动重算并落库当前岗位匹配（失败不阻断移除）
    """
    key = _skill_name_key(skill)
    if not key:
        raise ValueError("请指定要移除的技能名")
    student_id = int(student_id)
    conn = get_conn()
    affected_job_codes: list[tuple[str, str]] = []
    removed_items: list[str] = []
    unsynced_tasks: list[int] = []
    match_job_code = ""
    completeness_out = None
    try:
        ensure_learning_tables(conn)
        ensure_match_results_table(conn)
        srow = conn.execute(
            "SELECT name, profile_json, completeness, competitiveness FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()
        if srow is None:
            raise ValueError(f"学生画像不存在：{student_id}")
        profile = json.loads(srow["profile_json"] or "{}")
        skills = list(profile.get("专业技能") or [])
        kept_skills: list[str] = []
        for item in skills:
            if _skill_name_key(item) == key:
                removed_items.append(str(item))
            else:
                kept_skills.append(item)
        if not removed_items:
            raise ValueError(f"画像中不存在该技能：{str(skill).strip()}")

        # 关联成长计划任务：已同步且包含该技能的任务恢复为未记入
        rows = conn.execute(
            "SELECT t.id, t.skill_tags, p.status AS plan_status, p.job_code AS job_code"
            " FROM learning_tasks t JOIN learning_plans p ON p.id = t.plan_id"
            " WHERE p.student_id = ? AND t.synced_at != ''",
            (student_id,),
        ).fetchall()
        for row in rows:
            try:
                tags = json.loads(row["skill_tags"] or "[]")
            except (TypeError, ValueError):
                tags = []
            if any(_skill_name_key(t) == key for t in tags):
                unsynced_tasks.append(int(row["id"]))
                if row["job_code"]:
                    affected_job_codes.append((str(row["plan_status"] or ""), str(row["job_code"])))

        evidence = _prune_skill_evidence(list(profile.get("画像依据") or []), key)
        archive_profile(
            student_id, srow["profile_json"], srow["completeness"], srow["competitiveness"],
            source="skill_remove",
        )
        profile["专业技能"] = kept_skills
        if "画像依据" in profile:
            profile["画像依据"] = evidence
        completeness = srow["completeness"]
        try:
            from server.app.models.student import StudentExtraction
            from server.app.services.students import compute_completeness

            completeness = compute_completeness(StudentExtraction.model_validate(profile))
        except Exception:  # noqa: BLE001 结构不全时保留原完整度（口径诚实）
            pass
        conn.execute(
            "UPDATE students SET profile_json = ?, completeness = ? WHERE id = ?",
            (json.dumps(profile, ensure_ascii=False), completeness, student_id),
        )
        if unsynced_tasks:
            placeholders = ",".join("?" for _ in unsynced_tasks)
            conn.execute(
                f"UPDATE learning_tasks SET synced_at = '' WHERE id IN ({placeholders})",
                tuple(unsynced_tasks),
            )
        conn.commit()
        completeness_out = completeness
        # 目标岗位优先级：当前计划岗位 > 关联计划岗位 > 最近一次单岗匹配岗位
        active_jobs = [code for status, code in affected_job_codes if status == "active"]
        if active_jobs:
            match_job_code = active_jobs[0]
        elif affected_job_codes:
            match_job_code = affected_job_codes[0][1]
        else:
            row = conn.execute(
                "SELECT job_code FROM match_results WHERE student_id = ?"
                " AND source IN ('single', 'compare') AND job_code != ''"
                " ORDER BY id DESC LIMIT 1",
                (student_id,),
            ).fetchone()
            if row:
                match_job_code = str(row["job_code"] or "")
    finally:
        conn.close()

    removed_name = removed_items[0].split("：", 1)[0].split(":", 1)[0].strip()
    base_tip = f"已从画像移除技能「{removed_name}」"
    if unsynced_tasks:
        base_tip += "，关联成长计划任务已恢复为未记入"
    match_info = None
    match_updated = False
    match_error = ""
    if match_job_code:
        try:
            match_info = _refresh_match_after_sync(student_id, match_job_code)
            match_updated = True
        except Exception as exc:  # noqa: BLE001 匹配刷新失败不阻断技能移除
            match_error = str(exc)[:160]
    if match_updated and match_info:
        prev = match_info.get("previous_total")
        delta = f"{prev} → {match_info.get('总分')}" if prev is not None else f"{match_info.get('总分')}"
        tip = f"{base_tip}；当前岗位匹配已更新：{delta}（{match_info.get('匹配等级', '')}）"
    elif match_error:
        tip = f"{base_tip}；当前岗位匹配更新失败，可稍后重新匹配"
    else:
        tip = base_tip
    return {
        "student_id": student_id,
        "removed_skill": removed_items[0].split("：", 1)[0].split(":", 1)[0].strip(),
        "removed_items": removed_items,
        "unsynced_tasks": unsynced_tasks,
        "completeness": completeness_out,
        "match_updated": match_updated,
        "match": match_info,
        "match_error": match_error,
        "提示": tip,
    }


def add_task(plan_id: int, payload: dict) -> dict | None:
    """手动添加任务（学生资产可增）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute("SELECT MAX(sort) AS m FROM learning_tasks WHERE plan_id = ?", (plan_id,)).fetchone()
        cur = conn.execute(
            "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 预计投入, 验收标准, 资源起点, sort,"
            " source_type, source_ref_id, source_skill) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', 0, '')",
            (
                plan_id,
                payload.get("阶段") or "短期",
                payload.get("事项", ""),
                payload.get("预计投入", ""),
                payload.get("验收标准", ""),
                payload.get("资源起点", ""),
                (row["m"] if row and row["m"] is not None else -1) + 1,
            ),
        )
        conn.commit()
        task_id = int(cur.lastrowid)
    finally:
        conn.close()
    return get_plan(plan_id)


def delete_task(plan_id: int, task_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        conn.execute("DELETE FROM learning_tasks WHERE id = ? AND plan_id = ?", (task_id, plan_id))
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def reactivate_plan(plan_id: int) -> dict | None:
    """把旧计划恢复为当前计划：同岗位原当前计划自动转为旧计划，画像不回滚。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute(
            "SELECT id, student_id, job_code, status FROM learning_plans WHERE id = ?",
            (plan_id,),
        ).fetchone()
        if row is None:
            return None
        if row["status"] == "active":
            return get_plan(plan_id)
        conn.execute(
            "UPDATE learning_plans SET status = 'archived',"
            " archived_at = datetime('now', 'localtime'), updated_at = datetime('now', 'localtime')"
            " WHERE student_id = ? AND COALESCE(job_code, '') = ? AND status = 'active' AND id != ?",
            (row["student_id"], row["job_code"] or "", plan_id),
        )
        conn.execute(
            "UPDATE learning_plans SET status = 'active', archived_at = '',"
            " updated_at = datetime('now', 'localtime') WHERE id = ?",
            (plan_id,),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def delete_plan(plan_id: int) -> int:
    """删除计划前做审计补记：已同步过画像的技能来源任务即将删除，在学生画像依据中留痕。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        plan = conn.execute(
            "SELECT id, student_id, title FROM learning_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if plan is None:
            return 0
        synced_rows = conn.execute(
            "SELECT skill_tags FROM learning_tasks WHERE plan_id = ? AND synced_at != ''",
            (plan_id,),
        ).fetchall()
        synced_skills: list[str] = []
        for row in synced_rows:
            try:
                tags = json.loads(row["skill_tags"] or "[]")
            except (TypeError, ValueError):
                tags = []
            for skill in tags:
                if skill and skill not in synced_skills:
                    synced_skills.append(skill)
        if synced_skills:
            srow = conn.execute(
                "SELECT profile_json FROM students WHERE id = ?", (plan["student_id"],)
            ).fetchone()
            if srow:
                profile = json.loads(srow["profile_json"])
                evidence = list(profile.get("画像依据") or [])
                plan_title = str(plan["title"] or f"计划 {plan_id}").strip()
                short_title = plan_title if len(plan_title) <= 28 else plan_title[:28] + "…"
                note = f"成长计划《{short_title}》已删除，已同步技能保留：{'、'.join(synced_skills)}"
                if note not in evidence:
                    evidence.append(note)
                    profile["画像依据"] = evidence
                    conn.execute(
                        "UPDATE students SET profile_json = ? WHERE id = ?",
                        (json.dumps(profile, ensure_ascii=False), plan["student_id"]),
                    )
        conn.execute("DELETE FROM learning_tasks WHERE plan_id = ?", (plan_id,))
        cur = conn.execute("DELETE FROM learning_plans WHERE id = ?", (plan_id,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ---------- 画像版本化（re-upload 存档）与成长序列 ----------


def archive_profile(
    student_id: int,
    profile_json: str,
    completeness,
    competitiveness,
    source: str = "",
    plan_id: int = 0,
) -> int:
    """画像更新前存档旧画像（source 区分重传/计划同步，plan_id 关联来源计划）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        cur = conn.execute(
            "INSERT INTO profile_history"
            " (student_id, profile_json, completeness, competitiveness, source, plan_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (student_id, profile_json, completeness, competitiveness, source or "", int(plan_id or 0)),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def last_profile_updated(student_id: int) -> str:
    """画像最后更新时间 = profile_history 最新 archived_at（无历史则 students.created_at）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute(
            "SELECT MAX(archived_at) AS t FROM profile_history WHERE student_id = ?",
            (student_id,),
        ).fetchone()
        if row and row["t"]:
            return row["t"]
        srow = conn.execute(
            "SELECT created_at FROM students WHERE id = ?", (student_id,)
        ).fetchone()
    finally:
        conn.close()
    return srow["created_at"] if srow else ""


def growth_series(student_id: int, job_code: str | None = None) -> dict:
    """成长序列：match_results（仅 single/compare）+ 画像更新事件分隔标注。

    口径诚实：不重算历史分；re-upload 后新匹配基于新画像，前端按
    profile_events 在时间轴上画分隔。
    """
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        where, params = ["student_id = ?", "source IN ('single', 'compare')"], [student_id]
        if job_code:
            where.append("job_code = ?")
            params.append(job_code)
        rows = conn.execute(
            "SELECT id, job_code, source, total, grade, created_at FROM match_results "
            "WHERE " + " AND ".join(where) + " ORDER BY id ASC",
            params,
        ).fetchall()
        ensure_learning_tables(conn)
        events = [
            dict(e) for e in conn.execute(
                "SELECT id, archived_at FROM profile_history WHERE student_id = ? ORDER BY id",
                (student_id,),
            ).fetchall()
        ]
    finally:
        conn.close()
    items = []
    job_info: dict[str, tuple[str, str]] = {}
    conn = get_conn()
    try:
        for r in rows:
            if r["job_code"] not in job_info:
                jrow = conn.execute(
                    "SELECT 职位名称, 公司全称 FROM jobs WHERE 职位编码 = ?", (r["job_code"],)
                ).fetchone()
                job_info[r["job_code"]] = (
                    (jrow["职位名称"] if jrow else r["job_code"]),
                    ((jrow["公司全称"] or "") if jrow else ""),
                )
    finally:
        conn.close()
    for r in rows:
        title, company = job_info[r["job_code"]]
        items.append({
            "id": r["id"], "job_code": r["job_code"],
            "职位名称": title, "公司全称": company,
            "source": r["source"], "total": r["total"], "grade": r["grade"],
            "created_at": r["created_at"],
        })
    return {"items": items, "profile_events": events}
