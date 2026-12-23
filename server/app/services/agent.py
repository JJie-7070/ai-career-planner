# -*- coding: utf-8 -*-
"""Agent 会话循环状态机（前端形态改造批次 2，方案 B 融合式）。

- deepseek-flash 主通道，失败重试后降级 DashScope qwen-plus（记录实际 provider/model，日志留痕）
- max_steps=8 熔断；工具白名单；参数双向校验（校验失败回填自纠）
- 写操作 requires_confirm：循环强制转 awaiting_confirm，LLM 无权直发（物理隔离）
- 长任务（async_task）在生成器内轮询 tasks 表，SSE 实时推 tool_progress
- 会话与消息持久化 agent_sessions / agent_messages，可跨请求恢复

drive_session() 是唯一入口：生成器，yield SSE 事件 dict。
事件：tool_start / tool_progress / tool_done / need_confirmation / final_answer / error
"""

import json
import os
import re
import time
from collections import deque

from pydantic import BaseModel, Field, ValidationError

from server.app.core.db import ensure_agent_tables, get_conn
from server.app.core.llm import LLMError, chat_json, chat_with_tools, chat_with_tools_stream
from server.app.models.agent import FollowupsBlock
from server.app.services.agent_attachments import get_attachment
from server.app.services.agent_onboarding import bind_session_student, run_attachment_profile_task
from server.app.services.agent_tools import (
    AgentContext,
    TOOLS_BY_NAME,
    ToolError,
    _student_exists,
    tool_schemas,
    validate_args,
)
from server.app.services.task_runner import submit_task_detached

MAX_STEPS = 8
POLL_TIMEOUT_S = 240
RESULT_CLIP = 4000  # 工具结果回填 LLM 的体积上限（速览 payload 本身已裁剪）
# 上下文治理（阶段 B，可由环境变量覆盖）：
# 未摘要消息数超过触发阈值后，将较早轮次压缩为滚动摘要，仅保留最近 N 个完整轮次原文
SUMMARY_TRIGGER_MESSAGES = int(os.environ.get("AGENT_SUMMARY_TRIGGER_MESSAGES", "24"))
SUMMARY_KEEP_TURNS = int(os.environ.get("AGENT_KEEP_TURNS", "10"))
SUMMARY_DIGEST_CLIP = 6000

SYSTEM_TEMPLATE = """你是大学生职业规划智能体的 AI 助手，运行在工作台对话栏，负责把用户目标编排为工具调用并解释结果。
工具编排规则：
1. 一次只调用一个工具，等待结果再决定下一步；不要一次声明多个工具调用。
2. student_id 不确定时留空（系统自动使用当前学生），绝不编造 id、岗位编码或分数。
3. 用户明确要求执行写操作（如生成报告）且学生/岗位信息已明确时，直接调用对应工具——系统会自动向用户弹出确认卡，你不要在文本里重复请求确认；信息不足时先用查询工具补齐。
4. 工具结果 status=done 表示该操作已完整执行完毕：请以完成时态转述结果，用业务信息（岗位、公司、分数、是否完整）说明依据，不要说"已发起/请在确认卡确认"。
5. 诚实优先：数据不支持时直说，不做鼓励性空话；无法回答时说明缺什么数据；推断必须说明是推断。
面向用户的输出契约（硬约束，包含内部细节的回复会被系统打回重写）：
6. 禁止出现任何内部实现细节：工具名（get_* / run_match / create_report / navigate 等）、内部参数、表名、编号与算法术语（如 allow_llm、match_result #N、report #N、interview_session #N、长尾归一、词表、岗位池、中性分）。来源只用自然语言（如「匹配记录」「这次匹配」「方向推荐」）。
7. 对话语气，正文不超过 120 字；结论前置一句；不写"先说结论""建议下一步（选一个）"这类模板腔开头，不堆砌加粗小节标题。
8. 表格仅在确有 3 行以上对比数据时使用；数字取整（写 79 不写 79.0），百分比带 %。
9. 面向用户的文本与表格不要输出岗位编码（CC/CCL 开头的长编码）或任何记录编号，岗位用「职位名称 + 公司 + 薪资」表示。
10. 每次最终回复（不再调用工具的那一轮）末尾追加一个后续操作块，格式如下（前后不附加其他说明）：
【后续操作】
```json
{{"followups": [{{"label": "跑一次匹配", "type": "fill", "value": "帮我匹配 Java 岗"}}, {{"label": "查看得分依据", "type": "route", "value": "/match?match_id=12"}}]}}
```
后续操作要求：最多 3 项；label 不超过 8 个字；type 只能是 fill（value 为建议用户说的原话）或 route（value 为 / 开头的站内路由，可带 student_id/job_code/match_id/report_id 参数定位）；没有合适的操作时省略整个块。
当前学生上下文：{student_line}
无学生档案时：先简短说明需要先创建画像，并给出「我的画像」上传简历或表单填写两种方式；用户只是询问平台用法或通用职业问题时正常回答，不要调用需要学生数据的工具，也不要编造数据。
"""


def _system_prompt(ctx: AgentContext) -> str:
    line = (
        f"#{ctx.default_student_id} {ctx.student_name}"
        if ctx.default_student_id
        else "未选择（尚无画像：先引导用户到「我的画像」创建；工具会返回提示）"
    )
    return SYSTEM_TEMPLATE.format(student_line=line)


# ---------- 输出契约：followups 解析 + 违规校验 + 兜底清洗 ----------

FOLLOWUP_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
CONTRACT_FORBIDDEN_RE = re.compile(
    r"get_[a-z_]+|run_match|create_report|sync_profile_from_task|optimize_resume"
    r"|start_mock_interview|chat_with_tools|navigate"
    r"|create_plan|regenerate_plan|update_profile_from_text|update_plan_task"
    r"|search_jobs|refresh_direction_matrix|create_profile_from_upload"
    r"|allow_llm|tool_choice|stream_options|系统提示词"
    r"|match_result\s*#?\d*|interview_session\s*#?\d*|report\s*#\d+"
    r"|长尾归一|未归一|诚实拒绝|词表|岗位池|中性分"
    r"|CC(?:L)?[A-Z0-9]{8,}"
)
# 兜底清洗映射：重写仍失败时把工具名替换为对应的业务用语
_CONTRACT_FALLBACK = {
    "get_student_summary": "画像摘要", "get_direction_top": "方向推荐",
    "get_match_history": "匹配历史", "get_match_detail": "得分依据",
    "get_report_status": "报告状态", "get_plan_status": "计划进度",
    "get_plan_tasks": "计划任务", "get_interview_summary": "面试评估摘要",
    "get_profile_status": "画像状态", "get_report_detail": "报告摘要",
    "run_match": "人岗匹配", "create_report": "生成报告",
    "sync_profile_from_task": "技能记入画像", "optimize_resume": "简历优化",
    "start_mock_interview": "模拟面试", "navigate": "页面跳转",
    "create_plan": "生成成长计划", "regenerate_plan": "重新生成成长计划",
    "update_profile_from_text": "补充画像信息", "update_plan_task": "更新计划任务",
    "search_jobs": "搜索岗位", "refresh_direction_matrix": "更新方向推荐",
    "create_profile_from_upload": "上传简历生成画像",
}


def _parse_followups(text: str) -> tuple[str, list[dict]]:
    """剥离回复尾部的后续操作块：返回清洗后文本与合法 followups 列表（≤3）。

    解析失败静默降级为无 chips（Pydantic 校验 + 白名单 type），不影响正文展示。
    """
    items: list[dict] = []
    clean = text
    for m in FOLLOWUP_FENCE_RE.finditer(text):
        raw = m.group(1)
        if '"followups"' not in raw:
            continue
        try:
            spec = FollowupsBlock.model_validate_json(raw)
            items = [{"label": i.label, "type": i.type, "value": i.value} for i in spec.followups]
        except ValidationError:
            items = []
        clean = text[: m.start()] + text[m.end():]
        break
    clean = clean.replace("【后续操作】", "").strip()
    return clean, items


def _contract_violations(text: str) -> list[str]:
    return sorted(set(CONTRACT_FORBIDDEN_RE.findall(text)))


def _final_reply(
    messages: list[dict], schemas: list[dict], raw_text: str, stats: dict | None = None
) -> tuple[str, list[dict]]:
    """final 分支净化管线：解析 followups → 契约校验 → 违规打回重写一次 → 兜底清洗。

    重写走非流式（低频路径，少一条流式分支）；重写失败保留原回复不阻塞会话。
    stats（可选）用于回写是否触发重写的质量观测标记。
    """
    final, followups = _parse_followups(raw_text)
    violations = _contract_violations(final)
    if stats is not None and violations:
        stats["rewritten"] = True
    if violations:
        instruction = (
            f"你刚才面向用户的回复是：\n{final}\n\n"
            f"其中包含内部实现细节：{'、'.join(violations[:6])}。"
            "请重写这段回复：去除全部工具名与内部参数口径，保持结论与建议含义不变，"
            "语气口语化、正文不超过 120 字，末尾保留【后续操作】块。只输出重写后的回复。"
        )
        try:
            message, _ = chat_with_tools(messages + [{"role": "user", "content": instruction}], schemas)
            if not message.get("tool_calls"):
                rewritten = (message.get("content") or "").strip()
                if rewritten:
                    cand, cand_followups = _parse_followups(rewritten)
                    if not _contract_violations(cand):
                        final, followups = cand, (cand_followups or followups)
        except LLMError:
            pass  # 重写失败：保留原回复，走兜底清洗
    if _contract_violations(final):
        for token, label in _CONTRACT_FALLBACK.items():
            final = final.replace(token, label)
        final = _sanitize_internal_terms(final)
        final = CONTRACT_FORBIDDEN_RE.sub("", final)
        final = re.sub(r"依据\s*[（(]?[（(]?\s*$", "", final.strip())
    final = _sanitize_internal_terms(final)
    return final.strip(), followups


def _sanitize_internal_terms(text: str) -> str:
    """面向用户的兜底清洗：历史消息与兜底重写后仍可能残留内部编号/算法术语。"""
    text = re.sub(r"match_result\s*#?\d*", "匹配记录", text, flags=re.I)
    text = re.sub(r"interview_session\s*#?\d*", "模拟面试", text, flags=re.I)
    text = re.sub(r"report\s*#\d+", "生涯报告", text, flags=re.I)
    text = re.sub(r"CC(?:L)?[A-Z0-9]{8,}", "", text)
    for old, new in (
        ("长尾归一", "技能名称识别"),
        ("未归一", "暂未识别"),
        ("诚实拒绝，", ""),
        ("诚实拒绝", ""),
        ("词表", "标准技能"),
        ("岗位池", "可推荐岗位"),
        ("中性分", "居中水平"),
        ("矩阵推荐", "方向推荐"),
        ("证据链", "得分依据"),
        ("四维", "四方面"),
        ("同步技能到画像", "技能记入画像"),
        ("点亮", "掌握"),
    ):
        text = text.replace(old, new)
    return text


# ---------- 会话与消息持久化 ----------


def _load_session(session_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        row = conn.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def _update_session(session_id: int, **fields) -> None:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(
            f"UPDATE agent_sessions SET {sets}, updated_at = datetime('now', 'localtime') WHERE id = ?",
            (*fields.values(), session_id),
        )
        conn.commit()
    finally:
        conn.close()


def _add_message(session_id: int, role: str, content: str = "", tool_name: str = "", tool_args: str = "", tool_result: str = "") -> None:
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        conn.execute(
            "INSERT INTO agent_messages (session_id, role, content, tool_name, tool_args, tool_result)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, role, content, tool_name, tool_args, tool_result),
        )
        conn.commit()
    finally:
        conn.close()


def _load_message_rows(session_id: int, after_id: int = 0) -> list[dict]:
    """读取会话消息行（id 升序）；after_id>0 时只取尚未摘要的消息。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, role, content, tool_name, tool_args, tool_result FROM agent_messages"
            " WHERE session_id = ? AND id > ? ORDER BY id",
            (session_id, int(after_id or 0)),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _rows_to_messages(rows: list[dict]) -> list[dict]:
    """agent_messages 行 → OpenAI 消息格式（user / assistant(tool_calls) / tool）。"""
    messages: list[dict] = []
    for r in rows:
        if r["role"] == "user":
            messages.append({"role": "user", "content": r["content"]})
        elif r["role"] == "assistant":
            if r["tool_args"]:
                calls = json.loads(r["tool_args"])
                messages.append({
                    "role": "assistant",
                    "content": r["content"] or None,
                    "tool_calls": [
                        {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                        for c in calls
                    ],
                })
            else:
                messages.append({"role": "assistant", "content": r["content"]})
        elif r["role"] == "tool":
            tj = json.loads(r["tool_result"] or "{}")
            messages.append({"role": "tool", "tool_call_id": tj.get("tool_call_id", ""), "content": tj.get("content", "")})
    return messages


def _load_messages(session_id: int, after_id: int = 0) -> list[dict]:
    """会话消息 → OpenAI 消息格式；默认全量（历史重放/测试），after_id 用于摘要后窗口。"""
    return _rows_to_messages(_load_message_rows(session_id, after_id))


# ---------- 上下文治理（阶段 B）：按完整轮次滚动摘要 ----------

class SessionSummary(BaseModel):
    """滚动摘要输出（早期对话压缩为 ≤300 字摘要）。"""

    summary: str = Field(default="", description="会话历史摘要：目标、已确认事实/业务编号、未完成事项；不超过 300 字")


SUMMARY_SYSTEM = (
    "你是会话摘要器。把给定的历史对话压缩成不超过 300 字的中文摘要，保留：用户的长期目标与约束、"
    "已经完成的业务操作及其结果（如匹配了哪个岗位、是否已生成报告）、尚未完成/待确认的事项。"
    "不要记录内部编号、表名或算法术语。"
    "不得编造历史中没有的事实；只输出 JSON 对象。"
)


def _group_turns(rows: list[dict]) -> list[list[dict]]:
    """按 user 消息切分完整轮次（assistant tool_calls 与 tool 结果保留在同一轮内，避免破坏配对）。"""
    groups: list[list[dict]] = []
    for r in rows:
        if r["role"] == "user" or not groups:
            groups.append([r])
        else:
            groups[-1].append(r)
    return groups


def _digest_rows(rows: list[dict]) -> str:
    """待摘要轮次 → 供摘要模型的确定性文本摘要（每行限长，整体截断控 token）。"""
    lines = []
    for r in rows:
        role = r["role"]
        if role == "user":
            lines.append(f"用户：{(r.get('content') or '')[:400]}")
        elif role == "assistant":
            if r.get("tool_args"):
                try:
                    calls = json.loads(r["tool_args"])
                    desc = "、".join(f"{c.get('name')}({str(c.get('arguments'))[:120]})" for c in calls)
                except (ValueError, TypeError):
                    desc = (r.get("tool_args") or "")[:200]
                lines.append(f"助手调用工具：{desc}")
            elif r.get("content"):
                lines.append(f"助手：{(r.get('content') or '')[:400]}")
        elif role == "tool":
            try:
                tj = json.loads(r.get("tool_result") or "{}")
                content = str(tj.get("content", ""))
            except (ValueError, TypeError):
                content = str(r.get("tool_result") or "")
            lines.append(f"工具结果（{r.get('tool_name') or ''}）：{content[:300]}")
    text = "\n".join(lines)
    return text if len(text) <= SUMMARY_DIGEST_CLIP else text[-SUMMARY_DIGEST_CLIP:]


def _compact_context(session_id: int, session: dict) -> tuple[str, int]:
    """超过阈值时把较早轮次压缩为滚动摘要，返回 (summary, summary_upto_id)。

    - 不删除 agent_messages 原文（审计可回放），只决定喂给模型的消息窗口；
    - 只在完整轮次边界裁剪（保留最近 SUMMARY_KEEP_TURNS 轮），不拆散 tool_calls 与 tool；
    - 摘要模型调用失败时放弃本次压缩，保留原文继续对话（不丢上下文）。
    """
    summary = session.get("summary") or ""
    upto = int(session.get("summary_upto_id") or 0)
    rows = _load_message_rows(session_id, upto)
    if len(rows) <= SUMMARY_TRIGGER_MESSAGES:
        return summary, upto
    groups = _group_turns(rows)
    if len(groups) <= SUMMARY_KEEP_TURNS:
        return summary, upto
    old_rows = [r for g in groups[:-SUMMARY_KEEP_TURNS] for r in g]
    if not old_rows:
        return summary, upto
    prompt = (
        (f"## 既有摘要\n{summary}\n\n" if summary else "")
        + "## 待压缩的较早对话\n" + _digest_rows(old_rows)
        + "\n\n## 输出\n输出 JSON：{\"summary\": \"...\"}"
    )
    try:
        parsed, _ = chat_json(
            prompt, SessionSummary, system=SUMMARY_SYSTEM, temperature=0.2, thinking=False, cache=False
        )
        new_summary = (parsed.summary or "").strip()
    except Exception:  # noqa: BLE001 摘要失败不阻塞会话：保留原文窗口
        return summary, upto
    if not new_summary:
        return summary, upto
    new_upto = max(int(r["id"]) for r in old_rows)
    _update_session(session_id, summary=new_summary, summary_upto_id=new_upto)
    return new_summary, new_upto


def _bump_metrics(session_id: int, steps: int, tool_failures: int, rewrite_count: int, elapsed_ms: int) -> None:
    """累计会话质量观测指标（步数/工具失败/重写/耗时），不改变会话状态。"""
    conn = get_conn()
    try:
        ensure_agent_tables(conn)
        conn.execute(
            "UPDATE agent_sessions SET steps = COALESCE(steps, 0) + ?,"
            " tool_failures = COALESCE(tool_failures, 0) + ?,"
            " rewrite_count = COALESCE(rewrite_count, 0) + ?,"
            " elapsed_ms = COALESCE(elapsed_ms, 0) + ? WHERE id = ?",
            (int(steps), int(tool_failures), int(rewrite_count), int(elapsed_ms), session_id),
        )
        conn.commit()
    finally:
        conn.close()


def _clip(text: str) -> str:
    return text if len(text) <= RESULT_CLIP else text[:RESULT_CLIP] + "…（已截断）"


def _poll_task(task_id: int, tool: str):
    """轮询 tasks 表（生成器）：tool_progress 实时事件，终态 poll_done 携带速览 payload。"""
    from server.app.services.task_runner import get_task

    started = time.perf_counter()
    while True:
        task = get_task(task_id)
        if task is None:
            yield {"type": "poll_done", "payload": {"status": "error", "detail": f"任务不存在：{task_id}"}}
            return
        yield {"type": "tool_progress", "tool": tool, "task_id": task_id,
               "progress": task["progress"], "stage": task["stage"]}
        if task["status"] == "done":
            r = task["result"] or {}
            if tool == "create_report":
                payload = {
                    "status": "done", "报告id": r.get("id"), "complete": r.get("complete"),
                    "详情路由": f"/reports?report_id={r.get('id')}", "依据": "生涯报告已生成",
                }
            elif tool == "optimize_resume":
                did = r.get("document_id")
                payload = {
                    "status": "done",
                    "document_id": did,
                    "岗位": r.get("职位名称", ""),
                    "template_name": r.get("template_name", ""),
                    "changes": r.get("changes", 0),
                    "rejected": r.get("rejected", 0),
                    "suggestions": r.get("suggestions", 0),
                    "详情路由": f"/prep?tab=resume&document_id={did}",
                    "依据": f"resume_document #{did}",
                }
            elif tool in ("create_plan", "regenerate_plan"):
                pid = r.get("id")
                payload = {
                    "status": "done",
                    "plan_id": pid,
                    "student_id": r.get("student_id"),
                    "标题": r.get("title", ""),
                    "岗位": r.get("job_name", ""),
                    "任务数": len(r.get("任务") or []),
                    "进度": r.get("进度", {}),
                    "详情路由": f"/plan?plan_id={pid}&student_id={r.get('student_id')}",
                    "依据": "本次生成的成长计划",
                }
            else:
                payload = {"status": "done", **r}
            yield {"type": "poll_done", "payload": payload}
            return
        if task["status"] == "error":
            yield {"type": "poll_done", "payload": {"status": "error", "detail": task["error"]}}
            return
        if time.perf_counter() - started > POLL_TIMEOUT_S:
            yield {"type": "poll_done", "payload": {"status": "error", "detail": "任务超时，请稍后重试或到对应页面查看"}}
            return
        time.sleep(1.5)


def _persist_tool_result(session_id: int, call_id: str, tool_name: str, payload: dict) -> str:
    """落库 tool 消息并返回回填 LLM 的文本。done 前缀消除"已完成/已启动"歧义。"""
    result_text = _clip(json.dumps(payload, ensure_ascii=False))
    if payload.get("status") == "done":
        result_text = "【该写操作已经用户确认并完整执行完毕，结果如下】\n" + result_text
    _add_message(
        session_id, "tool", tool_name=tool_name,
        tool_result=json.dumps({"tool_call_id": call_id, "content": result_text}, ensure_ascii=False),
    )
    return result_text


# ---------- 循环主体 ----------


def drive_session(
    session_id: int,
    approved_pending: bool = False,
    reject_note: str = "",
    attachment_id: int | None = None,
    user: dict | None = None,
):
    """驱动一个 Agent 会话：生成器，逐个 yield SSE 事件 dict。"""
    session = _load_session(session_id)
    if session is None:
        yield {"type": "error", "detail": f"会话不存在：{session_id}"}
        return

    ctx = AgentContext(
        default_student_id=session["student_id"],
        student_name="",
        user=user,
    )
    student_row = None
    if ctx.default_student_id:
        student_row = _student_exists(ctx.default_student_id)
        ctx.student_name = (student_row["name"] if student_row else "") or f"学生 {ctx.default_student_id}"

    events: deque = deque()

    def emit(event: dict) -> None:
        events.append(event)

    started = time.perf_counter()
    steps = 0
    tool_failures = 0
    rewrite_count = 0

    def flush_metrics() -> None:
        _bump_metrics(
            session_id, steps, tool_failures, rewrite_count,
            int((time.perf_counter() - started) * 1000),
        )

    # 上下文治理：超阈值时压缩早期轮次，只保留摘要 + 最近窗口原文
    summary_text, summary_upto = _compact_context(session_id, session)
    system_content = _system_prompt(ctx)
    if summary_text:
        system_content += (
            "\n\n## 本会话早期对话摘要（较早轮次已压缩，原文仍保留在记录中）\n" + summary_text
        )
    messages = [{"role": "system", "content": system_content}] + _load_messages(
        session_id, after_id=summary_upto
    )
    schemas = tool_schemas()

    # 输入框附件：确定性建档前置步骤（不交给 LLM 选工具），成功后继续处理用户文字意图
    if attachment_id is not None:
        tool_name = "create_profile_from_upload"
        call_id = f"upload_{attachment_id}"
        yield {"type": "tool_start", "tool": tool_name}
        yield {"type": "tool_progress", "tool": tool_name, "stage": "正在校验简历附件", "progress": 5}
        attachment = get_attachment(int(attachment_id))
        err = ""
        if attachment is None:
            err = "简历附件不存在"
        elif int(attachment.get("session_id") or 0) != int(session_id):
            err = "简历附件不属于当前会话"
        elif attachment.get("status") != "staged":
            err = "该简历附件已处理或已失效，请重新上传"
        elif attachment.get("user_id") is not None and (
            not user or int(user.get("uid") or 0) != int(attachment["user_id"])
        ):
            err = "简历附件不属于当前用户"
        calls = [{
            "id": call_id,
            "name": tool_name,
            "arguments": json.dumps({"attachment_id": int(attachment_id)}, ensure_ascii=False),
        }]
        _add_message(session_id, "assistant", content="", tool_args=json.dumps(calls, ensure_ascii=False))
        messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": calls[0]["arguments"]},
            }],
        })
        if err:
            tool_failures += 1
            payload = {"status": "error", "detail": err}
        else:
            task_id = submit_task_detached(
                "agent_profile_upload",
                {"attachment_id": int(attachment_id)},
                lambda progress: run_attachment_profile_task(int(attachment_id), progress),
            )
            payload = None
            for event in _poll_task(task_id, tool_name):
                if event["type"] == "poll_done":
                    payload = event["payload"]
                else:
                    yield event
            if payload is None:
                payload = {"status": "error", "detail": "简历解析任务异常结束"}
            if payload.get("status") == "done":
                new_sid = int(payload["student_id"])
                if int(session.get("student_id") or 0) != new_sid:
                    bind_session_student(session_id, new_sid)
                    session["student_id"] = new_sid
                ctx.default_student_id = new_sid
                row = _student_exists(new_sid)
                ctx.student_name = (row["name"] if row else "") or f"学生 {new_sid}"
                refreshed = _system_prompt(ctx)
                if summary_text:
                    refreshed += (
                        "\n\n## 本会话早期对话摘要（较早轮次已压缩，原文仍保留在记录中）\n" + summary_text
                    )
                messages[0]["content"] = refreshed
            else:
                tool_failures += 1
        result_text = _persist_tool_result(session_id, call_id, tool_name, payload)
        messages.append({"role": "tool", "tool_call_id": call_id, "content": result_text})
        yield {
            "type": "tool_done",
            "tool": tool_name,
            "card_type": "profile",
            "payload": payload,
        }

    # 恢复确认暂停：执行或拒绝挂起的写操作
    if session["status"] == "awaiting_confirm":
        pending_name = session["pending_tool"]
        try:
            pending = json.loads(session["pending_args"] or "{}")
        except json.JSONDecodeError:
            pending = {}
        call_id = pending.get("call_id", "")
        arguments = pending.get("arguments", "{}")
        spec = TOOLS_BY_NAME.get(pending_name)
        if spec is None:
            tool_failures += 1
            result_payload = {"status": "error", "detail": f"挂起工具已不存在：{pending_name}"}
            _add_message(session_id, "tool", tool_name=pending_name,
                         tool_result=json.dumps({"tool_call_id": call_id, "content": json.dumps(result_payload, ensure_ascii=False)}, ensure_ascii=False))
        elif approved_pending:
            yield {"type": "tool_start", "tool": pending_name}
            yield {"type": "tool_progress", "tool": pending_name, "stage": "用户已确认，执行中"}
            try:
                args_obj = validate_args(spec, arguments)
                result_payload = spec.handler(args_obj, ctx, emit)
                # 长任务：确认恢复后同样轮询到终态，把最终结果（而非 started）回填 LLM
                if spec.async_task and result_payload.get("status") == "started":
                    for event in _poll_task(result_payload["task_id"], pending_name):
                        if event["type"] == "poll_done":
                            result_payload = event["payload"]
                        else:
                            yield event
            except ToolError as exc:
                result_payload = {"status": "error", "detail": str(exc)}
            except Exception as exc:  # noqa: BLE001 单工具失败不中断会话
                result_payload = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}
            if result_payload.get("status") == "error":
                tool_failures += 1
            result_text = _clip(json.dumps(result_payload, ensure_ascii=False))
            if result_payload.get("status") == "done":
                result_text = "【该写操作已经用户确认并完整执行完毕，结果如下】\n" + result_text
            _add_message(session_id, "tool", tool_name=pending_name,
                         tool_result=json.dumps({"tool_call_id": call_id, "content": result_text}, ensure_ascii=False))
            messages.append({"role": "tool", "tool_call_id": call_id, "content": result_text})
            yield {"type": "tool_done", "tool": pending_name, "card_type": spec.card_type, "payload": result_payload}
        else:
            result_payload = {"status": "rejected", "detail": reject_note or "用户取消了该操作"}
            result_text = _clip(json.dumps(result_payload, ensure_ascii=False))
            _add_message(session_id, "tool", tool_name=pending_name,
                         tool_result=json.dumps({"tool_call_id": call_id, "content": result_text}, ensure_ascii=False))
            messages.append({"role": "tool", "tool_call_id": call_id, "content": result_text})
        _update_session(session_id, status="running", pending_tool="", pending_args="")

    while steps < MAX_STEPS:
        steps += 1
        # 流式 LLM 调用：text 增量逐字转发前端（answer_delta），tool_calls 增量内部组装
        message: dict | None = None
        try:
            for delta in chat_with_tools_stream(messages, schemas):
                if delta["type"] == "text_delta":
                    yield {"type": "answer_delta", "text": delta["content"]}
                else:
                    message = delta["message"]
        except LLMError as exc:
            _update_session(session_id, status="error", error=str(exc))
            flush_metrics()
            yield {"type": "error", "detail": f"模型调用失败：{exc}。可用下方快捷指令重试"}
            return
        if message is None:  # 防御：流未产出 completed（不会发生，chat_with_tools_stream 保证终事件）
            flush_metrics()
            yield {"type": "error", "detail": "模型流式响应异常中断，请重试"}
            return

        tool_calls = message.get("tool_calls") or []
        content = message.get("content")

        if not tool_calls:
            raw = (content or "").strip() or "（模型未返回内容，请重试）"
            reply_stats: dict = {}
            final, followups = _final_reply(messages, schemas, raw, reply_stats)
            if reply_stats.get("rewritten"):
                rewrite_count += 1
            _add_message(session_id, "assistant", content=final)
            _update_session(session_id, status="done")
            flush_metrics()
            yield {"type": "final_answer", "text": final, "followups": followups}
            return

        # assistant tool_calls 持久化（openai 兼容格式可还原）
        calls = [
            {"id": c.get("id", ""), "name": c["function"]["name"], "arguments": c["function"].get("arguments", "{}")}
            for c in tool_calls
        ]
        _add_message(session_id, "assistant", content=content or "", tool_args=json.dumps(calls, ensure_ascii=False))
        messages.append({
            "role": "assistant",
            "content": content or None,
            "tool_calls": [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in calls
            ],
        })

        for c in calls:
            call_id, name, arguments = c["id"], c["name"], c["arguments"]
            spec = TOOLS_BY_NAME.get(name)
            if spec is None:
                tool_failures += 1
                result_payload = {"status": "error", "detail": f"未知工具：{name}，可用：{'、'.join(TOOLS_BY_NAME)}"}
            elif spec.requires_confirm:
                # 确认闸（物理隔离）：LLM 无权直发写工具
                _update_session(
                    session_id, status="awaiting_confirm", pending_tool=name,
                    pending_args=json.dumps({"call_id": call_id, "arguments": arguments}, ensure_ascii=False),
                )
                flush_metrics()
                yield {
                    "type": "need_confirmation",
                    "tool": name,
                    "call_id": call_id,
                    "card_type": spec.card_type,
                    "arguments": json.loads(arguments or "{}"),
                    "描述": spec.effective_description,
                }
                return
            else:
                yield {"type": "tool_start", "tool": name}
                try:
                    args_obj = validate_args(spec, arguments)
                    result_payload = spec.handler(args_obj, ctx, emit)
                    # 长任务：生成器内轮询 tasks 表，实时推 tool_progress
                    if spec.async_task and result_payload.get("status") == "started":
                        for event in _poll_task(result_payload["task_id"], name):
                            if event["type"] == "poll_done":
                                result_payload = event["payload"]
                            else:
                                yield event
                except ToolError as exc:
                    result_payload = {"status": "error", "detail": str(exc)}
                except Exception as exc:  # noqa: BLE001 单工具失败不中断会话
                    result_payload = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}
                if result_payload.get("status") == "error":
                    tool_failures += 1

            result_text = _persist_tool_result(session_id, call_id, name, result_payload)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": result_text})
            # 排空进度事件后再推结果
            while events:
                yield events.popleft()
            # 失败也发 tool_done：前端据此移除进行中进度卡并展示错误
            yield {
                "type": "tool_done",
                "tool": name,
                "card_type": spec.card_type if spec is not None else "",
                "payload": result_payload,
            }

    _update_session(session_id, status="error", error="步数上限")
    flush_metrics()
    yield {"type": "final_answer", "text": "已达单次会话步数上限，已停止执行。请拆分任务后重试，或使用快捷指令。"}
