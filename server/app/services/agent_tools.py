# -*- coding: utf-8 -*-
"""Agent 工具注册表（前端形态改造批次 2，方案 B 融合式）。

每个工具 = 既有服务函数的薄包装：
- 参数 Pydantic 模型 → JSON Schema 给 LLM，执行前二次校验（双向设防）
- 实体校验（学生/岗位存在性）失败抛 ToolError，回填给 LLM 自纠
- 写操作 requires_confirm=True：循环强制转入确认暂停，LLM 无权直发（物理隔离）
- 结果为裁剪后的速览 payload：控 token，兼作前端速览卡数据
- 学生 ID 可缺省：由编排器注入当前学生，LLM 不猜主键（实测模型会幻觉参数）
"""

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, ValidationError

from server.app.core.db import ensure_learning_tables, get_conn
from server.app.models.agent import (
    InterviewSummaryArgs,
    MatchDetailArgs,
    MatchRunArgs,
    MockInterviewArgs,
    NavigateArgs,
    PlanCreateArgs,
    PlanRegenerateArgs,
    PlanTaskUpdateArgs,
    ProfileStatusArgs,
    ProfileSkillRemoveArgs,
    ProfileTextArgs,
    RefreshMatrixArgs,
    ReportCreateArgs,
    ReportDetailArgs,
    ResumeOptimizeArgs,
    SearchJobsArgs,
    StudentRef,
    TaskRef,
)
from server.app.services.insights import compute_student_directions, get_matrix, is_it_job, run_matrix_task
from server.app.services.learning_plan import (
    collect_seeds,
    create_plan as create_plan_service,
    get_plan,
    last_profile_updated,
    list_plans,
    remove_profile_skill,
    sync_task_to_profile,
    update_task_fields,
    update_task_status,
)
from server.app.services.match_store import get_latest_match, save_match_result
from server.app.services.matching import run_match
from server.app.services.profile_supplement import supplement_profile_from_text
from server.app.services.report import (
    check_completeness,
    generate_report,
    get_report,
    list_reports,
    save_report,
)
from server.app.services.resume_store import latest_upload
from server.app.services.task_runner import submit_task_detached

logger = logging.getLogger(__name__)


class ToolError(RuntimeError):
    """工具执行期可恢复错误：回填给 LLM 自纠。"""


def _num(v) -> float | int | None:
    """数字净化：整数值去掉 .0 浮点尾巴（79.0 → 79），None 原样。"""
    if isinstance(v, (int, float)) and float(v).is_integer():
        return int(v)
    return v


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable
    requires_confirm: bool = False
    async_task: bool = False  # handler 返回 {"status": "started", "task_id"}，循环轮询 tasks 表
    card_type: str = ""  # 前端速览卡类型：match / report / resume / 空
    skill: str = ""  # 领域技能标识（阶段 B：查询工具留空，复杂技能工具填技能名）
    artifact: str = ""  # 技能产物类型：docx / interview_session / 空
    capability: str = ""  # 能力分类：read / write / navigate（缺省按 requires_confirm 自动推导）
    version: str = "1.0"  # 工具协议版本（参数或语义不兼容变更时递增）
    timeout_s: int = 0  # 工具级超时提示（0 表示沿用循环默认值）
    display: str = "card"  # 结果展示：card=渲染结果卡；silent=只回填模型由最终回答统一呈现

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").isalnum():
            raise ValueError(f"工具名不合法：{self.name!r}（仅允许小写字母、数字与下划线）")
        if not (isinstance(self.args_model, type) and issubclass(self.args_model, BaseModel)):
            raise TypeError(f"工具 {self.name} 的 args_model 必须是 Pydantic BaseModel 子类")
        if not callable(self.handler):
            raise TypeError(f"工具 {self.name} 的 handler 必须可调用")
        if self.display not in ("card", "silent"):
            raise ValueError(f"工具 {self.name} 的 display 不合法：{self.display!r}")
        if not self.capability:
            if self.name == "navigate":
                self.capability = "navigate"
            elif self.requires_confirm:
                self.capability = "write"
            else:
                self.capability = "read"

    @property
    def effective_description(self) -> str:
        """面向 LLM 的工具描述：从元数据自动补齐约束后缀，避免手写描述与协议漂移。"""
        text = self.description.strip()
        extras: list[str] = []
        if self.requires_confirm and "需用户确认" not in text:
            extras.append("写操作，需用户确认")
        if self.requires_confirm and "明确要求" not in text:
            extras.append("仅在用户明确要求执行时调用，咨询类问题先回答分析建议")
        if self.async_task and "异步" not in text and "耗时" not in text:
            extras.append("异步长任务")
        if self.capability == "navigate" and "只读" not in text:
            extras.append("只读导航")
        return f"{text}（{'；'.join(extras)}）" if extras else text


_REGISTERED_TOOLS: list[ToolSpec] = []
_TOOL_NAMES: set[str] = set()


def register_tool(
    name: str,
    description: str,
    args_model: type[BaseModel],
    *,
    requires_confirm: bool = False,
    async_task: bool = False,
    card_type: str = "",
    skill: str = "",
    artifact: str = "",
    capability: str = "",
    version: str = "1.0",
    timeout_s: int = 0,
    display: str = "card",
):
    """工具注册装饰器：新增工具 = Pydantic 参数模型 + handler + 本装饰器元数据。

    声明即注册（导入模块时进入注册表），重名/参数模型非 BaseModel 会立即报错，
    避免手写列表漏改或描述与确认闸口径不一致。
    """

    def decorator(fn: Callable) -> Callable:
        if name in _TOOL_NAMES:
            raise ValueError(f"重复注册 Agent 工具：{name}")
        spec = ToolSpec(
            name=name,
            description=description,
            args_model=args_model,
            handler=fn,
            requires_confirm=requires_confirm,
            async_task=async_task,
            card_type=card_type,
            skill=skill,
            artifact=artifact,
            capability=capability,
            version=version,
            timeout_s=timeout_s,
            display=display,
        )
        _REGISTERED_TOOLS.append(spec)
        _TOOL_NAMES.add(name)
        return fn

    return decorator


@dataclass
class AgentContext:
    default_student_id: int | None = None
    student_name: str = ""
    user: dict | None = None
    # 仅测试/内部工具直调允许显式传学生 ID；生产请求默认关闭，无当前学生时拒绝学生级工具
    allow_explicit_student: bool = False


# ---------- 实体解析 ----------


def _student_exists(student_id: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, profile_json, completeness, competitiveness, user_id"
            " FROM students WHERE id = ?",
            (int(student_id),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def _job_profile_brief(job_code: str) -> dict:
    """岗位画像摘要（岗位侧要求）：供 Agent 对比岗位本身的要求差异，而非只看学生缺口。"""
    conn = get_conn()
    try:
        job_row = conn.execute(
            "SELECT 职位名称, 公司全称, 所属行业, 薪资范围, 职位描述 FROM jobs WHERE 职位编码 = ?",
            (job_code,),
        ).fetchone()
        portrait_row = conn.execute(
            "SELECT portrait_json, is_calibrated FROM job_portraits WHERE job_code = ?",
            (job_code,),
        ).fetchone()
    finally:
        conn.close()
    if job_row is None:
        return {}
    try:
        portrait = json.loads(portrait_row["portrait_json"]) if portrait_row and portrait_row["portrait_json"] else {}
    except (ValueError, TypeError):
        portrait = {}
    ability = {
        k: portrait.get(k) for k in ("抗压能力", "沟通能力", "学习能力", "创新能力", "实习能力")
        if portrait.get(k) and portrait.get(k) != "岗位未明确说明"
    }
    jd = (job_row["职位描述"] or "").strip()
    brief = {
        "岗位": job_row["职位名称"],
        "公司": job_row["公司全称"] or "",
        "行业": job_row["所属行业"] or "",
        "薪资": job_row["薪资范围"] or "",
        "岗位画像已校准": bool(portrait_row["is_calibrated"]) if portrait_row else False,
        "岗位技能要求": [str(s) for s in (portrait.get("专业技能") or [])][:8],
        "岗位能力要求": ability,
        "证书要求": [str(s) for s in (portrait.get("证书要求") or [])][:5],
        "岗位职责摘要": jd[:180] + ("…" if len(jd) > 180 else ""),
    }
    return brief


def _assert_student_owned(student: dict, ctx: AgentContext) -> None:
    """工具层学生归属校验：登录用户仅能操作自己的画像；匿名仅能操作未绑定档案。"""
    owner = student.get("user_id")
    uid = int(ctx.user["uid"]) if ctx.user and ctx.user.get("uid") else None
    if owner is None:
        if uid is not None:
            raise ToolError("该学生画像不属于当前账号，禁止访问")
        return
    if uid is None or int(owner) != int(uid):
        raise ToolError("该学生画像不属于当前账号，禁止访问")


def _resolve_student(args: StudentRef, ctx: AgentContext) -> int:
    # 学生 ID 确定性注入：有当前学生上下文时不允许 LLM 越权指定其他学生
    if ctx.default_student_id:
        if args.student_id and int(args.student_id) != int(ctx.default_student_id):
            raise ToolError(
                f"仅能操作当前学生（#{ctx.default_student_id}），禁止访问其他学生 #{args.student_id}"
            )
        sid = ctx.default_student_id
    else:
        sid = args.student_id
    if not sid:
        raise ToolError("当前没有可用的学生画像，请先创建或选择画像后再操作")
    student = _student_exists(sid)
    if student is None:
        raise ToolError(f"学生不存在：{sid}，请核对后重试")
    if not ctx.default_student_id and not ctx.allow_explicit_student:
        raise ToolError("当前没有可用的学生画像，请先创建或选择画像后再操作")
    _assert_student_owned(student, ctx)
    return int(sid)


SEARCH_SYNONYMS = (
    ("ai", ("人工智能", "机器学习", "深度学习", "大模型", "算法")),
    ("人工智能", ("人工智能", "机器学习", "深度学习", "大模型")),
    ("大模型", ("大模型", "RAG", "Prompt", "大语言模型")),
    ("算法", ("算法", "机器学习", "深度学习", "PyTorch", "TensorFlow")),
    ("后端", ("Java", "服务端", "后端开发")),
    ("运维", ("运维", "Linux", "Docker", "Kubernetes")),
    ("数据", ("数据分析", "数据开发", "数据挖掘", "数据仓库")),
)
_NON_CS_TITLE_HINTS = ("销售", "客服", "运营", "审核", "律师", "行政", "人事", "财务", "电话", "商务", "BD")
_NON_CS_JD_HINTS = ("材料", "化学", "能源", "电池", "盐差", "固态电解质", "二维离子")


def _search_jobs(keyword: str, limit: int = 5) -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT j.职位编码, j.职位名称, j.公司全称, j.薪资范围 "
            "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
            "WHERE p.portrait_json IS NOT NULL AND (j.职位名称 LIKE ? OR j.公司全称 LIKE ?) "
            "ORDER BY j.id LIMIT ?",
            (f"%{keyword}%", f"%{keyword}%", int(limit)),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows]
        # 无标题/公司命中时按方向同义词检索 JD（如 AI 应用/算法/运维），并排除非计算机噪声岗位
        low = (keyword or "").lower()
        terms: list[str] = []
        for trigger, syns in SEARCH_SYNONYMS:
            if trigger in low:
                terms.extend(syns)
        if not terms:
            terms = [keyword]
        like_sql = " OR ".join("j.职位描述 LIKE ?" for _ in terms)
        params = [f"%{t}%" for t in terms]
        rows = conn.execute(
            "SELECT j.职位编码, j.职位名称, j.公司全称, j.薪资范围, j.所属行业, j.职位描述, p.is_calibrated "
            "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
            f"WHERE p.portrait_json IS NOT NULL AND ({like_sql}) "
            "ORDER BY p.is_calibrated DESC, j.id LIMIT 60",
            params,
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        title = r["职位名称"] or ""
        jd = r["职位描述"] or ""
        industry = r["所属行业"] or ""
        if any(k in title for k in _NON_CS_TITLE_HINTS):
            continue
        if not (is_it_job(title, industry) or title in ("科研人员",)):
            continue
        if any(k in jd for k in _NON_CS_JD_HINTS):
            continue
        out.append({
            "职位编码": r["职位编码"], "职位名称": title,
            "公司全称": r["公司全称"], "薪资范围": r["薪资范围"],
        })
        if len(out) >= limit:
            break
    return out


def _resolve_job(job_code: str, job_keyword: str) -> dict:
    """岗位解析：job_code 优先校验；否则关键词搜索——多候选时返回候选清单让 LLM 回问用户。"""
    if job_code:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT j.职位编码, j.职位名称, j.公司全称, j.薪资范围 "
                "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
                "WHERE p.portrait_json IS NOT NULL AND j.职位编码 = ?",
                (job_code,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ToolError(f"岗位不存在或无画像数据：{job_code}")
        return dict(row)
    if not job_keyword:
        raise ToolError("需要提供岗位关键词或职位编码")
    rows = _search_jobs(job_keyword)
    if not rows:
        raise ToolError(f"未找到关键词“{job_keyword}”对应的有画像岗位")
    if len(rows) == 1:
        return rows[0]
    return {"_candidates": rows}


def _maybe_ambiguous(job: dict) -> dict | None:
    if "_candidates" in job:
        return {
            "status": "ambiguous",
            "候选岗位": job["_candidates"],
            "提示": "匹配到多个岗位，请用户选择后重试（不要替用户猜）",
        }
    return None


# ---------- 查询工具（免确认） ----------


@register_tool(
    "get_student_summary",
    "查询学生画像摘要（学历/专业/完整度/竞争力/技能）",
    StudentRef,
    card_type="summary",
    display="silent",
)
def h_student_summary(args: StudentRef, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    row = _student_exists(sid)
    profile = json.loads(row["profile_json"] or "{}")
    skills = profile.get("专业技能") or []
    return {
        "学生": f"{row['name'] or '学生 ' + str(sid)}（id={sid}）",
        "学历": profile.get("学历", ""),
        "专业": profile.get("专业", ""),
        "完整度": _num(row["completeness"]),
        "竞争力": _num(row["competitiveness"]),
        "技能条数": len(skills),
        "技能摘录": skills[:8],
    }


@register_tool("get_match_history", "查询学生最近匹配历史", StudentRef, display="silent")
def h_match_history(args: StudentRef, ctx: AgentContext, emit) -> dict:
    from server.app.services.match_store import list_match_history

    sid = _resolve_student(args, ctx)
    items = list_match_history(sid, limit=20)
    conn = get_conn()
    try:
        for it in items:
            row = conn.execute("SELECT 职位名称 FROM jobs WHERE 职位编码 = ?", (it["job_code"],)).fetchone()
            it["岗位"] = row["职位名称"] if row else it["job_code"]
    finally:
        conn.close()
    # 同一岗位历史匹配分数不随画像变化（不重算历史分），重复条目按岗位去重只留最新一条
    seen: set[str] = set()
    dedup = []
    for it in items:
        if it["job_code"] in seen:
            continue
        seen.add(it["job_code"])
        it["total"] = _num(it["total"])
        dedup.append(it)
    return {"最近匹配": dedup[:4], "依据": "历史匹配记录"}


@register_tool("get_report_status", "查询学生报告生成状态", StudentRef, display="silent")
def h_report_status(args: StudentRef, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    items = list_reports(sid)[:3]
    return {
        "最近报告": [
            {"id": i["id"], "岗位": i.get("职位名称", ""), "完整": i.get("complete", True), "时间": i.get("created_at")}
            for i in items
        ]
    }


@register_tool("get_plan_status", "查询学生成长计划与进度", StudentRef, display="silent")
def h_plan_status(args: StudentRef, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    plans = list_plans(sid)
    return {"计划": [{"id": p["id"], "标题": p["title"], "进度": p["进度"]} for p in plans]}


@register_tool(
    "get_direction_top",
    "查询该学生最匹配的方向推荐（尚未纳入矩阵或画像更新后，自动按最新画像计算）",
    StudentRef,
    card_type="directions",
    display="silent",
)
def h_direction_top(args: StudentRef, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    m = get_matrix()
    idx = next(
        (i for i, s in enumerate(m.get("学生") or []) if s["student_id"] == sid), None
    ) if m.get("batch_id") else None
    stale_ids = m.get("stale_students")
    is_stale = sid in stale_ids if isinstance(stale_ids, list) else bool(m.get("stale"))
    if idx is not None and not is_stale:
        rows = [
            {"岗位": j["职位名称"], "分数": _num(m["matrix"][idx][k])}
            for k, j in enumerate(m["岗位"])
            if m["matrix"][idx][k] is not None
        ]
        rows.sort(key=lambda r: r["分数"], reverse=True)
        # 面向用户的输出不带内部口径/列来源标签；分数为矩阵确定性口径（与手动匹配有系统性小差）
        return {"方向推荐": rows[:4]}
    # 未纳入矩阵或画像更新后：按最新画像现算该学生的方向推荐，避免首次使用被更新确认打断
    rows = [{"岗位": r["岗位"], "分数": _num(r["分数"])} for r in compute_student_directions(sid)]
    if not rows:
        return {"提示": "暂无可推荐的方向：画像信息不足或缺少已校准代表岗"}
    return {"方向推荐": rows}


@register_tool(
    "get_match_detail",
    "查询单条匹配的完整证据链（四维得分/技能命中缺失/逐维证据摘要，可解读差距）",
    MatchDetailArgs,
    card_type="match",
    display="silent",
)
def h_match_detail(args: MatchDetailArgs, ctx: AgentContext, emit) -> dict:
    """单条匹配的完整证据链摘要：归属校验 + result_json 结构化（补"只能跳页"的能力缺口）。"""
    from server.app.core.db import ensure_match_results_table

    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        row = conn.execute(
            "SELECT id, student_id, job_code, total, grade, result_json, created_at"
            " FROM match_results WHERE id = ?",
            (int(args.match_id),),
        ).fetchone()
        job_row = None
        if row is not None:
            job_row = conn.execute(
                "SELECT 职位名称, 公司全称 FROM jobs WHERE 职位编码 = ?", (row["job_code"],)
            ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ToolError(f"匹配记录不存在：{args.match_id}")
    if not ctx.default_student_id:
        raise ToolError("当前没有可用的学生画像，请先创建或选择画像后再操作")
    if row["student_id"] != ctx.default_student_id:
        raise ToolError(f"匹配记录 {args.match_id} 不属于当前学生，禁止查看")
    student = _student_exists(ctx.default_student_id)
    if student is not None:
        _assert_student_owned(student, ctx)
    result = json.loads(row["result_json"] or "{}")
    dims = {d["维度"]: _num(d["得分"]) for d in result.get("dimensions", [])}
    skills = result.get("技能匹配", {})
    evidence = result.get("dimensions", [])
    # 证据摘要：逐维压缩为条目级（项/技能 + 状态 + 说明），供模型解读"差在哪"，控 token
    digest = []
    for d in evidence:
        chain = d.get("证据链")
        if isinstance(chain, list):
            entries = [
                {"项": i.get("项") or i.get("技能") or i.get("维度", ""), "状态": i.get("状态", ""), "说明": i.get("说明", "")}
                for i in chain[:8]
            ]
        elif isinstance(chain, dict):
            entries = [
                {"技能": i.get("技能", ""), "状态": i.get("状态", "")} for i in chain.get("items", [])[:10]
            ]
        else:
            entries = []
        digest.append({"维度": d.get("维度"), "得分": d.get("得分"), "条目": entries})
    return {
        "status": "done",
        "match_result_id": row["id"],
        "岗位": job_row["职位名称"] if job_row else row["job_code"],
        "公司": job_row["公司全称"] if job_row else "",
        "总分": _num(row["total"]),
        "匹配等级": row["grade"],
        "维度得分": dims,
        "命中技能": skills.get("matched_skills", []),
        "缺失技能": skills.get("missing_skills", [])[:8],
        "岗位画像摘要": _job_profile_brief(row["job_code"]),
        "依据": "本次匹配结果",
        "详情路由": f"/match?match_id={row['id']}&student_id={row['student_id']}&job_code={row['job_code']}",
        "匹配时间": row["created_at"],
        "证据摘要": digest,
    }


# ---------- 执行工具 ----------


def _match_and_plan_chain(student_id: int, job: dict, progress) -> dict:
    """Agent 组合任务：人岗匹配落库 + 自动生成并保存对应生涯规划。"""
    job_code = job["职位编码"]
    progress(5, "执行人岗匹配")
    result = run_match(student_id, job_code, None)
    conn = get_conn()
    try:
        record_id = save_match_result(conn, student_id, job_code, "single", result)
    finally:
        conn.close()
    progress(20, "匹配完成，开始生成生涯规划")
    report = generate_report(
        student_id,
        job_code,
        None,
        progress=lambda p, s="": progress(20 + int((p or 0) * 0.75), s),
        match_result_id=record_id,
    )
    progress(95, "检查完整性并保存")
    completeness = check_completeness(report)
    report_id = save_report(
        student_id, job_code, report, completeness, match_result_id=record_id
    )
    return {
        "student_id": student_id,
        "job_code": job_code,
        "job_name": job.get("职位名称", ""),
        "company": job.get("公司全称", ""),
        "job_brief": _job_profile_brief(job_code),
        "match_result_id": record_id,
        "result": result,
        "report_id": report_id,
        "report_title": getattr(report, "标题", "") or "",
        "complete": bool(completeness.get("complete", True)),
    }


@register_tool(
    "run_match",
    "为学生与指定岗位执行人岗匹配，并自动生成匹配结果与生涯规划（耗时约 1 分钟）",
    MatchRunArgs,
    requires_confirm=True,
    async_task=True,
    card_type="match",
    display="card",
)
def h_run_match(args: MatchRunArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    task_id = submit_task_detached(
        "match_and_plan",
        {"student_id": sid, "job_code": job["职位编码"]},
        lambda progress: _match_and_plan_chain(sid, job, progress),
    )
    return {"status": "started", "task_id": task_id, "岗位": job["职位名称"]}


def _report_chain(student_id: int, job_code: str, progress) -> dict:
    """与 POST /api/reports 任务主体同链路：生成 → 完整性检查 → 入库。"""
    # 复用该学生该岗位最近一次匹配快照，让报告第一章能展示完整匹配结果与证据链
    latest = get_latest_match(student_id, job_code)
    match_result_id = int(latest["id"]) if latest else 0
    report = generate_report(
        student_id, job_code, None, progress=progress, match_result_id=match_result_id or None
    )
    progress(95, "检查报告完整性并保存")
    completeness = check_completeness(report)
    report_id = save_report(
        student_id, job_code, report, completeness, match_result_id=match_result_id
    )
    return {"id": report_id, "complete": completeness.get("complete", True)}


@register_tool(
    "create_report",
    "为学生与指定岗位单独生成或重新生成生涯报告与生涯规划（写操作，需用户确认；耗时约 1 分钟）",
    ReportCreateArgs,
    requires_confirm=True,
    async_task=True,
    card_type="report",
)
def h_create_report(args: ReportCreateArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    # 经统一执行器脱离请求生命周期执行，Agent 循环轮询 tasks 表（与前端轮询同一进度语义）
    task_id = submit_task_detached(
        "report",
        {"student_id": sid, "job_code": job["职位编码"]},
        lambda progress: _report_chain(sid, job["职位编码"], progress),
    )
    return {"status": "started", "task_id": task_id, "岗位": job["职位名称"]}


@register_tool(
    "optimize_resume",
    "简历优化 Skill：读取已保存的原始简历与目标岗位，按内置模板改写并输出优化后的 docx（写操作，需用户确认；只基于原简历已有事实，不编造经历）",
    ResumeOptimizeArgs,
    requires_confirm=True,
    async_task=True,
    card_type="resume",
    skill="简历优化",
    artifact="docx",
)
def h_optimize_resume(args: ResumeOptimizeArgs, ctx: AgentContext, emit) -> dict:
    """简历优化 Skill：校验学生/岗位/原始简历/模板后创建异步任务（docx 产物）。"""
    from server.app.services.resume_skill import TEMPLATES_BY_ID, run_optimize_task
    from server.app.services.resume_store import latest_upload

    sid = _resolve_student(args, ctx)
    job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    if latest_upload(sid) is None:
        raise ToolError("当前学生还没有保存的原始简历，请先在我的画像上传简历后再试")
    tpl = TEMPLATES_BY_ID.get((args.template_id or "tech").strip())
    if tpl is None:
        raise ToolError(f"简历模板不存在：{args.template_id}，可选：{'、'.join(TEMPLATES_BY_ID)}")
    task_id = submit_task_detached(
        "resume_optimize",
        {"student_id": sid, "job_code": job["职位编码"], "template_id": tpl["id"]},
        lambda progress: run_optimize_task(
            sid, job["职位编码"], tpl["id"], progress=progress
        ),
    )
    return {
        "status": "started",
        "task_id": task_id,
        "岗位": job["职位名称"],
        "模板": tpl["name"],
        "说明": "正在按岗位改写并渲染简历，约 30-60 秒",
    }


@register_tool(
    "start_mock_interview",
    "启动一次语音模拟面试（写操作，需用户确认；创建会话并跳转面试页；约 6 题，含 1-2 次追问）",
    MockInterviewArgs,
    requires_confirm=True,
    card_type="navigate",
    skill="模拟面试",
    artifact="interview_session",
)
def h_start_mock_interview(args: MockInterviewArgs, ctx: AgentContext, emit) -> dict:
    """模拟面试 Skill：校验学生/岗位/报告归属后创建会话与第一题，返回跳转路由。"""
    from server.app.services.interview import MODES, create_session

    sid = _resolve_student(args, ctx)
    job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    mode = (args.mode or "technical").strip()
    if mode not in MODES:
        raise ToolError(f"不支持的面试类型：{mode}，可选：{'、'.join(MODES)}")
    try:
        payload = create_session(sid, job["职位编码"], mode, args.report_id)
    except Exception as exc:  # noqa: BLE001 业务/LLM 异常回填给 LLM 自纠
        raise ToolError(str(exc)) from exc
    route = (
        f"/interview?session_id={payload['session_id']}&student_id={sid}"
        f"&job_code={job['职位编码']}"
    )
    return {
        "status": "done",
        "session_id": payload["session_id"],
        "route": route,
        "岗位": job["职位名称"],
        "模式": payload["mode_label"],
        "首题": (payload.get("current_question") or {}).get("question", ""),
        "依据": "本次模拟面试",
        "说明": "已创建模拟面试会话并跳转面试页",
    }


@register_tool(
    "get_interview_summary",
    "查询最近一次已完成模拟面试的评估摘要（总分/四维得分/薄弱技能/建议）",
    InterviewSummaryArgs,
    card_type="interview",
    display="silent",
)
def h_interview_summary(args: InterviewSummaryArgs, ctx: AgentContext, emit) -> dict:
    """读取最近一次已完成模拟面试的评估摘要，供主 Agent 解释结果。"""
    from server.app.services.interview import list_sessions, session_payload

    sid = _resolve_student(args, ctx)
    sessions = list_sessions(sid)
    finished = next((s for s in sessions if s["status"] == "finished" and s.get("overall_score") is not None), None)
    if finished is None:
        raise ToolError("当前学生还没有已完成评估的模拟面试，请先到求职准备完成一次")
    detail = session_payload(finished["session_id"], sid)
    ev = detail.get("evaluation") or {}
    dims = {d.get("dimension"): d.get("score") for d in ev.get("dimensions") or []}
    return {
        "status": "done",
        "session_id": detail["session_id"],
        "岗位": detail["职位名称"],
        "面试类型": detail["mode_label"],
        "总分": ev.get("overall_score"),
        "维度得分": dims,
        "摘要": ev.get("summary", ""),
        "优势": (ev.get("strengths") or [])[:4],
        "短板": (ev.get("weaknesses") or [])[:4],
        "薄弱技能": ev.get("weak_skills") or [],
        "建议": (ev.get("next_steps") or [])[:3],
        "详情路由": f"/interview?session_id={detail['session_id']}&student_id={sid}",
        "依据": "本次模拟面试评估",
        "完成时间": detail.get("ended_at", ""),
    }


@register_tool(
    "get_plan_tasks",
    "查询成长计划任务清单（含 task_id/映射技能/画像同步状态）",
    StudentRef,
    display="silent",
)
def h_plan_tasks(args: StudentRef, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    out = []
    for p in list_plans(sid)[:3]:
        detail = get_plan(p["id"])
        out.append({
            "计划id": p["id"],
            "标题": p["title"],
            "任务": [
                {"task_id": t["id"], "事项": t["事项"], "状态": t["status"],
                 "映射技能": t.get("skill_tags", []), "已同步画像": bool(t.get("synced_at"))}
                for t in detail["任务"]
            ],
        })
    return {"计划": out}


@register_tool(
    "sync_profile_from_task",
    "把已完成任务映射的技能同步进学生画像，并自动更新当前岗位匹配结果（写操作，需用户确认）",
    TaskRef,
    requires_confirm=True,
    card_type="sync",
)
def h_sync_profile(args: TaskRef, ctx: AgentContext, emit) -> dict:
    """同步任务技能到画像：校验任务归属当前学生（防跨学生写入）。"""
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute(
            "SELECT p.student_id, p.status FROM learning_tasks t JOIN learning_plans p ON p.id = t.plan_id"
            " WHERE t.id = ?",
            (int(args.task_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ToolError(f"学习任务不存在：{args.task_id}")
    if not ctx.default_student_id:
        raise ToolError("当前没有可用的学生画像，请先创建或选择画像后再操作")
    if row["student_id"] != ctx.default_student_id:
        raise ToolError(f"任务 {args.task_id} 不属于当前学生，禁止同步")
    if row["status"] == "archived":
        raise ToolError("旧计划只能查看，不能把任务技能记入画像")
    student = _student_exists(ctx.default_student_id)
    if student is not None:
        _assert_student_owned(student, ctx)
    try:
        return sync_task_to_profile(args.task_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


# ---------- 全流程增强工具 ----------


def _profile_card(student_id: int, action: str, extra: dict | None = None) -> dict:
    row = _student_exists(student_id)
    profile = {}
    if row:
        try:
            profile = json.loads(row.get("profile_json") or "{}")
        except (ValueError, TypeError):
            profile = {}
    payload = {
        "status": "done",
        "student_id": student_id,
        "操作": action,
        "姓名": profile.get("姓名") or (row.get("name") if row else ""),
        "学历": profile.get("学历") or "",
        "专业": profile.get("专业") or "",
        "完整度": _num(row.get("completeness")) if row else None,
        "竞争力": _num(row.get("competitiveness")) if row else None,
        "技能摘录": list(profile.get("专业技能") or [])[:8],
        "原始简历已保存": latest_upload(student_id) is not None,
        "详情路由": f"/student?student_id={student_id}",
        "依据": "当前学生画像",
    }
    if extra:
        payload.update(extra)
    return payload


@register_tool(
    "get_profile_status",
    "查询当前学生画像状态（完整度/竞争力/原始简历/计划是否基于旧画像）",
    ProfileStatusArgs,
    card_type="profile",
    display="silent",
)
def h_profile_status(args: ProfileStatusArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    plans = list_plans(sid)
    active = [p for p in plans if p.get("status") == "active"]
    extra = {
        "画像更新时间": last_profile_updated(sid),
        "当前计划是否基于旧画像": any(bool(p.get("stale")) for p in active),
        "计划数": len(plans),
        "提示": "画像已更新，建议重新计算方向推荐或复测" if any(bool(p.get("stale")) for p in active) else "",
    }
    return _profile_card(sid, "画像状态", extra)


@register_tool(
    "update_profile_from_text",
    "用文字补充学生画像事实（写操作，需用户确认；只抽取用户明确陈述，不编造）",
    ProfileTextArgs,
    requires_confirm=True,
    card_type="profile",
)
def h_update_profile_text(args: ProfileTextArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    try:
        res = supplement_profile_from_text(sid, args.text)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except Exception:  # noqa: BLE001 底层异常不直出给模型/用户，仅记录日志
        logger.exception("画像文字补充抽取失败 student_id=%s", sid)
        raise ToolError("补充内容抽取失败，请稍后重试") from None
    action = "补充画像" if res.get("updated") else "画像未变更"
    extra = {
        k: res.get(k)
        for k in ("提示", "新增", "更新字段", "完整度", "竞争力", "详情路由")
        if res.get(k) is not None
    }
    return _profile_card(sid, action, extra)


@register_tool(
    "remove_profile_skill",
    "从学生画像中移除指定技能（写操作，需用户确认；仅移除该技能及计划同步依据，关联任务恢复可重新记入，不调用 AI）",
    ProfileSkillRemoveArgs,
    requires_confirm=True,
    card_type="profile",
)
def h_remove_profile_skill(args: ProfileSkillRemoveArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    try:
        res = remove_profile_skill(sid, args.skill)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except Exception:  # noqa: BLE001 底层异常不直出给模型/用户，仅记录日志
        logger.exception("画像技能移除失败 student_id=%s", sid)
        raise ToolError("移除技能失败，请稍后重试") from None
    action = f"移除技能：{res.get('removed_skill', '')}".rstrip("：")
    extra = {
        k: res.get(k)
        for k in ("提示", "removed_skill", "unsynced_tasks", "match_updated", "match", "match_error")
        if res.get(k) is not None
    }
    return _profile_card(sid, action, extra)


def _start_plan_task(
    sid: int,
    job: dict,
    weekly_hours: int,
    extra_skills: list[str] | None = None,
    fallback_skills: list[str] | None = None,
) -> dict:
    job_code = job["职位编码"]
    job_name = job.get("职位名称", "")
    extra = [str(x).strip() for x in (extra_skills or []) if str(x).strip()]
    bundle = collect_seeds(sid, job_code, None, extra or None)
    if not bundle["seeds"] and fallback_skills:
        extra = [str(x).strip() for x in fallback_skills if str(x).strip()]
        bundle = collect_seeds(sid, job_code, None, extra or None)
    if not bundle["seeds"]:
        raise ToolError("暂无可用播种源：请先完成一次匹配、生成报告，或提供要补齐的技能")
    def _task(progress):
        result = create_plan_service(sid, job_code, int(weekly_hours), extra_skills=extra or None)
        return {**result, "job_name": job_name}
    task_id = submit_task_detached(
        "plan_create",
        {"student_id": sid, "job_code": job_code, "weekly_hours": int(weekly_hours)},
        _task,
    )
    return {
        "status": "started",
        "task_id": task_id,
        "岗位": job_name,
        "每周小时": int(weekly_hours),
    }


@register_tool(
    "create_plan",
    "为学生生成成长计划（写操作，需用户确认；异步约 10-20 秒；同岗位现有当前计划会转为旧计划）",
    PlanCreateArgs,
    requires_confirm=True,
    async_task=True,
    card_type="plan",
)
def h_create_plan(args: PlanCreateArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    return _start_plan_task(sid, job, int(args.weekly_hours), args.extra_skills)


@register_tool(
    "regenerate_plan",
    "重新生成成长计划（写操作，需用户确认；异步约 10-20 秒；旧同岗位计划会转为旧计划）",
    PlanRegenerateArgs,
    requires_confirm=True,
    async_task=True,
    card_type="plan",
)
def h_regenerate_plan(args: PlanRegenerateArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    weekly = args.weekly_hours
    job = None
    fallback_skills: list[str] = []
    if args.plan_id is not None:
        plan = get_plan(int(args.plan_id))
        if plan is None:
            raise ToolError(f"成长计划不存在：{args.plan_id}")
        if int(plan["student_id"]) != sid:
            raise ToolError(f"计划 {args.plan_id} 不属于当前学生，禁止重新生成")
        weekly = int(weekly or plan.get("weekly_hours") or 10)
        for t in plan.get("任务") or []:
            for sk in t.get("skill_tags") or []:
                if sk not in fallback_skills:
                    fallback_skills.append(sk)
        if not fallback_skills:
            fallback_skills = [str(t.get("事项") or "")[:60] for t in (plan.get("任务") or []) if t.get("事项")][:8]
        if plan.get("job_code"):
            try:
                job = _resolve_job(plan["job_code"], "")
            except ToolError:
                # 原岗位画像缺失时回退到调用参数里的岗位线索，避免无谓失败
                if not (args.job_code or args.job_keyword):
                    raise
                job = _resolve_job(args.job_code, args.job_keyword)
        else:
            job = _resolve_job(args.job_code, args.job_keyword)
    else:
        weekly = int(weekly or 10)
        job = _resolve_job(args.job_code, args.job_keyword)
    ambiguous = _maybe_ambiguous(job)
    if ambiguous:
        return ambiguous
    return _start_plan_task(sid, job, int(weekly), fallback_skills=fallback_skills)


@register_tool(
    "update_plan_task",
    "修改成长计划任务状态或内容（写操作，需用户确认；不自动同步画像）",
    PlanTaskUpdateArgs,
    requires_confirm=True,
    card_type="plan",
)
def h_update_plan_task(args: PlanTaskUpdateArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    conn = get_conn()
    try:
        ensure_learning_tables(conn)
        row = conn.execute(
            "SELECT p.id AS plan_id, p.student_id, p.status AS plan_status, p.job_code,"
            " j.职位名称 AS job_name"
            " FROM learning_tasks t JOIN learning_plans p ON p.id = t.plan_id"
            " LEFT JOIN jobs j ON j.职位编码 = p.job_code WHERE t.id = ?",
            (int(args.task_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ToolError(f"学习任务不存在：{args.task_id}")
    if int(row["student_id"]) != sid:
        raise ToolError(f"任务 {args.task_id} 不属于当前学生，禁止修改")
    if row["plan_status"] == "archived":
        raise ToolError("旧计划只能查看，不能修改任务")
    payload: dict = {}
    for key in ("title", "事项", "阶段", "验收项", "资源起点"):
        val = getattr(args, key)
        if val is not None:
            payload[key] = val
    if not payload and args.status is None:
        raise ToolError("未提供要修改的任务字段")
    try:
        data = update_task_fields(int(row["plan_id"]), int(args.task_id), payload) if payload else None
        if args.status is not None:
            data = update_task_status(int(row["plan_id"]), int(args.task_id), args.status)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if data is None:
        raise ToolError(f"学习任务不存在：{args.task_id}")
    task = next((t for t in data.get("任务", []) if int(t["id"]) == int(args.task_id)), {})
    return {
        "status": "done",
        "plan_id": int(row["plan_id"]),
        "student_id": sid,
        "标题": data.get("title", ""),
        "岗位": row["job_name"] or row["job_code"] or "",
        "任务标题": task.get("标题", ""),
        "任务状态": task.get("status", ""),
        "任务数": len(data.get("任务", [])),
        "进度": data.get("进度", {}),
        "详情路由": f"/plan?plan_id={int(row['plan_id'])}&student_id={sid}",
        "依据": "更新后的成长计划",
    }


@register_tool(
    "search_jobs",
    "按关键词搜索有画像的岗位候选（只读；多候选时请让用户选择，不要替用户猜）",
    SearchJobsArgs,
    display="silent",
)
def h_search_jobs(args: SearchJobsArgs, ctx: AgentContext, emit) -> dict:
    rows = _search_jobs(args.keyword, limit=int(args.limit))
    if not rows:
        return {"提示": f"未找到关键词“{args.keyword}”对应的有画像岗位", "岗位": []}
    return {
        "岗位": [
            {
                "职位编码": r["职位编码"],
                "职位名称": r["职位名称"],
                "公司全称": r.get("公司全称", ""),
                "薪资范围": r.get("薪资范围", ""),
            }
            for r in rows
        ],
        "依据": "岗位画像库",
    }


@register_tool(
    "get_report_detail",
    "读取最近或指定生涯报告的正文摘要（用于解释与追问，只读）",
    ReportDetailArgs,
    card_type="report",
    display="silent",
)
def h_report_detail(args: ReportDetailArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)
    report_id = args.report_id
    if report_id is None:
        items = list_reports(sid)
        if not items:
            raise ToolError("当前学生还没有生涯报告，请先生成一份")
        report_id = int(items[0]["id"])
    data = get_report(int(report_id))
    if data is None:
        raise ToolError(f"报告不存在：{report_id}")
    if int(data["student_id"]) != sid:
        raise ToolError(f"报告 {report_id} 不属于当前学生，禁止查看")
    content = data.get("report") or {}
    analysis = content.get("匹配分析") or {}
    goal = content.get("职业目标与路径") or {}
    evaluation = content.get("评估与调整") or {}
    plan = []
    for stage in (content.get("行动计划") or [])[:3]:
        actions = stage.get("行动项") or []
        plan.append({
            "阶段": stage.get("阶段", ""),
            "周期": stage.get("周期", ""),
            "事项": [str(a.get("事项", ""))[:80] for a in actions[:4] if isinstance(a, dict)],
        })
    return {
        "status": "done",
        "报告id": data["id"],
        "complete": bool((data.get("completeness") or {}).get("complete", True)),
        "标题": content.get("标题") or data.get("title") or "",
        "岗位": data.get("职位名称") or data.get("job_code") or "",
        "公司": data.get("公司全称") or "",
        "生成时间": (data.get("created_at") or "")[:16],
        "学生概况": str(content.get("学生概况") or "")[:300],
        "匹配等级": analysis.get("匹配等级", ""),
        "优势": (analysis.get("优势") or [])[:4],
        "短板": (analysis.get("短板") or [])[:4],
        "目标岗位": goal.get("目标岗位", ""),
        "路径说明": str(goal.get("路径说明") or "")[:300],
        "行动计划": plan,
        "评估周期": evaluation.get("评估周期", ""),
        "指标": (evaluation.get("指标") or [])[:5],
        "详情路由": f"/reports?report_id={data['id']}",
        "依据": "本次报告",
    }


@register_tool(
    "refresh_direction_matrix",
    "根据最新画像重新计算全部方向推荐结果",
    RefreshMatrixArgs,
    requires_confirm=True,
    async_task=True,
    card_type="directions",
)
def h_refresh_matrix(args: RefreshMatrixArgs, ctx: AgentContext, emit) -> dict:
    sid = _resolve_student(args, ctx)

    def _task(progress):
        res = run_matrix_task(progress, limit_students=50)
        m = get_matrix()
        idx = next((i for i, s in enumerate(m.get("学生") or []) if s.get("student_id") == sid), None)
        rows = []
        if idx is not None:
            rows = [
                {"岗位": j["职位名称"], "分数": _num(m["matrix"][idx][k])}
                for k, j in enumerate(m.get("岗位") or [])
                if m["matrix"][idx][k] is not None
            ]
            rows.sort(key=lambda r: r["分数"], reverse=True)
        return {"提示": "方向推荐已更新", "方向推荐": rows[:4], "组合数": res.get("组合数", 0)}

    task_id = submit_task_detached(
        "matrix_precompute", {"limit_students": 50}, _task
    )
    return {"status": "started", "task_id": task_id, "提示": "正在重新计算方向推荐"}


ROUTES = {
    "/match", "/reports", "/students", "/jobs", "/insights", "/student",
    "/explore", "/prep", "/plan", "/interview", "/workbench",
}
NAV_PARAM_KEYS = {"student_id", "job_code", "match_id", "report_id", "session_id"}


@register_tool(
    "navigate",
    "跳转到指定页面查看详情（可带 student_id/job_code/match_id 参数定位）",
    NavigateArgs,
    card_type="navigate",
)
def h_navigate(args: NavigateArgs, ctx: AgentContext, emit) -> dict:
    if args.route not in ROUTES:
        raise ToolError(f"不支持的路由：{args.route}，可选：{'、'.join(sorted(ROUTES))}")
    params = {k: str(v) for k, v in (args.params or {}).items() if k in NAV_PARAM_KEYS and str(v).strip()}
    query = "&".join(f"{k}={v}" for k, v in params.items())
    route = f"{args.route}?{query}" if query else args.route
    return {"route": route, "card_type_hint": "navigate"}


# ---------- 注册表 ----------

# 注册表由 @register_tool 装饰器自动收集（声明即注册）；以下为只读视图
TOOLS: list[ToolSpec] = list(_REGISTERED_TOOLS)
TOOLS_BY_NAME = {t.name: t for t in TOOLS}
if len(TOOLS_BY_NAME) != len(TOOLS):
    raise RuntimeError("Agent 工具注册表存在重名工具")


def tool_schemas() -> list[dict]:
    """注册表 → OpenAI tools 格式；描述由元数据自动补齐约束后缀。"""
    out = []
    for t in TOOLS:
        schema = t.args_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema.pop("$defs", None)
        out.append({
            "type": "function",
            "function": {"name": t.name, "description": t.effective_description, "parameters": schema},
        })
    return out


def validate_args(spec: ToolSpec, arguments: str) -> BaseModel:
    """参数二次校验：JSON 解析 + Pydantic 模型。失败抛 ToolError 供回填自纠。"""
    try:
        raw = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError(f"参数不是合法 JSON：{exc}") from exc
    try:
        return spec.args_model.model_validate(raw)
    except ValidationError as exc:
        raise ToolError(f"参数校验失败：{exc.errors()[0].get('msg', '')}（字段 {exc.errors()[0].get('loc', '')}）") from exc
