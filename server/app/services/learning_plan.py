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


class MilestoneTask(BaseModel):
    """里程碑任务（LLM 细化输出）。"""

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


def _latest_report_plan(student_id: int) -> list[dict] | None:
    """最新报告的行动计划快照：[{阶段, 事项}]。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT content_json FROM reports WHERE student_id = ? ORDER BY id DESC LIMIT 1",
            (student_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        content = json.loads(row["content_json"])
    except (ValueError, TypeError):
        return None
    stages = content.get("行动计划") or []
    seeds = []
    for stage in stages:
        for act in stage.get("行动项") or []:
            seeds.append({
                "阶段": stage.get("阶段") or "短期",
                "事项": act.get("事项", ""),
                "依据": act.get("依据", ""),
            })
    return seeds or None


def _match_gap_seeds(student_id: int, job_code: str) -> list[dict]:
    """无报告时的播种源：最新匹配记录的缺失技能 + 四维短板。"""
    latest = get_latest_match(student_id, job_code)
    if latest is None:
        return []
    skill = latest["result"].get("技能匹配", {})
    seeds = [
        {"阶段": "短期", "事项": f"补齐缺失技能：{s}"}
        for s in (skill.get("missing_skills") or [])[:MAX_SEEDS]
    ]
    for d in latest["result"].get("dimensions") or []:
        if d.get("得分", 100) < 55:
            seeds.append({"阶段": "中期", "事项": f"提升{d['维度']}维度（当前 {d['得分']} 分）"})
    return seeds[:MAX_SEEDS]


def _weak_seeds(weak_skills: list[str]) -> list[dict]:
    """面试演练薄弱技能（新：模拟面试评估 DB 持久化；旧：前端回填参数，措辞保持兼容）。"""
    return [
        {"阶段": "短期", "事项": f"面试演练薄弱项：{s}（重新练习回答并对照参考要点）"}
        for s in weak_skills[:MAX_SEEDS]
    ]


def _extra_skill_seeds(extra_skills: list[str]) -> list[dict]:
    """探方向缺失技能直接并入计划（确定性，不依赖 LLM 播种）。"""
    return [
        {"阶段": "短期", "事项": f"补齐缺失技能：{s}"}
        for s in extra_skills[:MAX_SEEDS]
    ]


def _latest_interview_weak_skills(student_id: int, job_code: str | None) -> tuple[list[str], str]:
    """读取最近一次已完成模拟面试的薄弱技能（DB 持久化，不再依赖 sessionStorage）。"""
    if not job_code:
        return [], ""
    try:
        from server.app.services.interview import latest_weak_skills

        return latest_weak_skills(student_id, job_code), ""
    except Exception:  # noqa: BLE001 面试模块尚未启用/表不存在
        return [], ""


def collect_seeds(
    student_id: int,
    job_code: str | None,
    weak_skills: list[str] | None,
    extra_skills: list[str] | None = None,
) -> dict:
    """播种源收集：报告行动计划 > 匹配短板，并补充薄弱技能与探方向缺失技能。"""
    seeds = _latest_report_plan(student_id) or []
    source = "report" if seeds else ""
    if not seeds and job_code:
        seeds = _match_gap_seeds(student_id, job_code)
        source = "match" if seeds else source
    if not weak_skills:
        db_weak, _ = _latest_interview_weak_skills(student_id, job_code)
        weak_skills = db_weak
    if weak_skills:
        seeds.extend(_weak_seeds(weak_skills))
        source = source or "weak"
    if extra_skills:
        seeds.extend(_extra_skill_seeds(extra_skills))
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
    return {"seeds": (weak_items + main + optional)[:MAX_SEEDS], "source": source}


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
        ' "任务": [{"阶段": "短期"|"中期", '
        '"标题": str（不超过 18 字的任务短标题，如 "补齐 MySQL 索引与慢查询"）, '
        '"事项": str（保留种子事项语义，1-2 句完整说明，说清要做什么，不重复标题）, '
        '"预计投入": str（展示文本，如 "约 20 小时 · 预计 4 周"）, '
        '"预计小时": number（预计总小时数，按每周约 ' + str(weekly_hours) + ' 小时校准，宁低勿高）, '
        '"预计周数": number（预计持续周数，可为小数，最少 1）, '
        '"验收项": [str]（2-4 条可逐条勾选的完成判据，具体到"能做出什么"，不写"学习XX"这种模糊表述，不要带 □ 符号）, '
        '"资源起点": str（1 条简短学习资源起点，如知识库文档方向或练习路径）}]}'
        '（任务数与种子事项一致，不新增不删除；岗位特色门槛类种子（如语言要求）保留但控制篇幅）'
    )
    prompt = (
        "## 输入数据\n"
        f"### 目标岗位\n{job_name or '未指定'}\n"
        f"### 每周可投入\n约 {weekly_hours} 小时\n"
        f"### 学生已掌握技能（避免安排重复入门任务）\n{json.dumps(known_skills or [], ensure_ascii=False)}\n"
        f"### 已有项目/实习经历（任务应在此基础上升级深化，而非从零重做）\n{json.dumps(existing_experiences or [], ensure_ascii=False)}\n"
        f"### 可引用的本地知识库文档（仅限以下名称，不得编造）\n{json.dumps(list(DOC_NAMES.values()), ensure_ascii=False)}\n"
        f"### 种子事项（逐条细化，不增删；依据仅作内容参考）\n"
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
        "6. 语言为简体中文；只输出符合 schema 的 JSON 对象。"
    )
    draft, _ = chat_json(prompt, PlanDraft, system=system, temperature=0.2, thinking=False, cache=True)
    return draft


def create_plan(
    student_id: int,
    job_code: str | None,
    weekly_hours: int,
    weak_skills: list[str] | None = None,
    extra_skills: list[str] | None = None,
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

    bundle = collect_seeds(student_id, job_code, weak_skills, extra_skills)
    if not bundle["seeds"]:
        raise ValueError("无可用播种源（无报告行动计划、无匹配短板、无薄弱技能/缺失技能），请先完成匹配或生成报告")

    profile = {}
    try:
        profile = json.loads(row["profile_json"] or "{}")
    except (ValueError, TypeError):
        profile = {}
    from server.app.core.lexicon import get_matcher

    profile_text = "；".join(
        list(profile.get("专业技能") or []) + list(profile.get("项目经历") or []) + list(profile.get("实习经历") or [])
    )
    known_skills = get_matcher().scan(profile_text)[:25]
    existing_experiences = [
        str(x)[:80] for x in (profile.get("项目经历") or [])[:5] + (profile.get("实习经历") or [])[:3]
    ]
    draft = _refine(bundle["seeds"], weekly_hours, job_name, known_skills, existing_experiences)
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
        cur = conn.execute(
            "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours, based_on_profile_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (student_id, job_code or "", draft.标题, weekly_hours, based_on),
        )
        plan_id = int(cur.lastrowid)
        for i, t in enumerate(draft.任务):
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
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, title, 预计投入, estimated_hours,"
                " estimated_weeks, 验收标准, acceptance_items, 资源起点, sort, skill_tags) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plan_id, t.阶段, t.事项, title, cost_text, hours, weeks,
                    acceptance_text, json.dumps(acceptance_items, ensure_ascii=False),
                    resource_start, i, json.dumps(tags, ensure_ascii=False),
                ),
            )
        # 种子来源留痕（审计）：追加到标题
        source_tag = {
            "report": "来自报告行动计划", "match": "来自匹配短板",
            "weak": "来自面试薄弱项", "explore": "来自探方向缺失技能", "": "综合生成",
        }.get(bundle["source"], "")
        conn.execute(
            "UPDATE learning_plans SET title = ? WHERE id = ?",
            (f"{draft.标题}（{source_tag}）", plan_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id)


def get_plan(plan_id: int) -> dict | None:
    """计划详情（含任务列表与进度统计）；老任务字段按正文兜底派生，空技能标签按词表回填。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        prow = conn.execute(
            "SELECT id, student_id, job_code, title, weekly_hours, status, based_on_profile_at,"
            " archived_at, created_at, updated_at FROM learning_plans WHERE id = ?",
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
            " 验收标准, acceptance_items, 资源起点, status, sort, skill_tags, synced_at "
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
    return {
        **dict(prow),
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
            " archived_at, created_at FROM learning_plans WHERE student_id = ?"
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


def add_task(plan_id: int, payload: dict) -> dict | None:
    """手动添加任务（学生资产可增）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute("SELECT MAX(sort) AS m FROM learning_tasks WHERE plan_id = ?", (plan_id,)).fetchone()
        cur = conn.execute(
            "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 预计投入, 验收标准, 资源起点, sort) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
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
