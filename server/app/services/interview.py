# -*- coding: utf-8 -*-
"""模拟面试服务（阶段 D + 升级批次）。

在原有确定性状态机基础上补充：
- P0：薄弱技能词表归一、追问上限语义约束、录音 60 秒硬上限、并发提交原子化、
  长回答评估口径统一、单会话删除
- P1：单题即时反馈、不会/跳过、参考答案与要点、面试深度与自适应提示、
  历史同岗位维度得分
- P2：四维 rubric 锚点公开、本地知识库检索引用、高频题库提示

仍保持：题目/追问/评估由 LLM 生成并通过 Pydantic 校验；状态推进由服务端确定性控制；
评估每维必须引用作答原文，未命中按 0 分并标注依据不足；音频临时文件用后即删。
"""

import json
import re
import tempfile
import wave
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from server.app.core.db import get_conn
from server.app.core.lexicon import get_matcher
from server.app.core.llm import chat_json
from server.app.models.interview import (
    AnswerFeedback,
    DimensionEvaluation,
    InterviewEvaluation,
    InterviewQuestion,
    QuestionGuidance,
)
from server.app.services.interview_knowledge import retrieve_knowledge, suggest_questions
from server.app.services.speech import SpeechError, transcribe_audio_file

MAX_QUESTIONS = 6
MAX_FOLLOWUPS = 2
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_SECONDS = 60
ANSWER_MAX_CHARS = 4000
MODES = {"technical": "技术面", "general": "综合面"}
DIFFICULTIES = {"basic": "基础面", "standard": "标准面", "deep": "深挖面"}
DIMENSIONS = ("专业准确性", "项目深度", "表达结构", "岗位契合度")
QUESTION_TYPES = ("技术", "项目", "综合", "HR")
SKIPPED_ANSWER = "（本题标记为不会，未作答）"

RUBRIC = [
    {
        "dimension": "专业准确性",
        "desc": "概念、原理、技术细节与边界是否正确",
        "levels": [
            {"range": "0-59", "desc": "核心概念错误或关键内容缺失"},
            {"range": "60-74", "desc": "基本正确，但细节不完整或停留在概念层"},
            {"range": "75-89", "desc": "准确完整，能说明适用边界与取舍"},
            {"range": "90-100", "desc": "准确深入，能结合原理与项目给出权衡"},
        ],
    },
    {
        "dimension": "项目深度",
        "desc": "是否讲清项目背景、个人贡献、难点与量化结果",
        "levels": [
            {"range": "0-59", "desc": "只复述功能，缺少个人贡献与细节"},
            {"range": "60-74", "desc": "能说明实现流程，缺少难点或量化结果"},
            {"range": "75-89", "desc": "讲清问题定位、方案对比与结果"},
            {"range": "90-100", "desc": "有完整技术攻关案例与可迁移复盘"},
        ],
    },
    {
        "dimension": "表达结构",
        "desc": "回答是否结论先行、层次清晰、信息密度合适",
        "levels": [
            {"range": "0-59", "desc": "答非所问或逻辑混乱"},
            {"range": "60-74", "desc": "能听懂但结构松散、重点不突出"},
            {"range": "75-89", "desc": "结论先行、分点清楚、详略得当"},
            {"range": "90-100", "desc": "结构严谨，能主动控制节奏与边界"},
        ],
    },
    {
        "dimension": "岗位契合度",
        "desc": "回答内容与目标岗位 JD 要求及学生真实经历的对应程度",
        "levels": [
            {"range": "0-59", "desc": "与岗位要求基本无关或无法判断"},
            {"range": "60-74", "desc": "体现部分岗位要求，关联不明确"},
            {"range": "75-89", "desc": "能对应 JD 多项要求并结合自身经历"},
            {"range": "90-100", "desc": "紧密贴合 JD 核心要求，有差异化证据"},
        ],
    },
]
OVERALL_RULE = "综合得分 = 四个维度得分的算术平均值四舍五入取整，不采用模型自报总分。"

MODE_INSTRUCTIONS = {
    "technical": "技术面：以技术题和项目题为主，考察概念原理、项目实现、问题排查与方案权衡，结合学生简历与目标岗位技能出题。",
    "general": "综合面：以综合题和 HR 行为面题为主，最多穿插 1 道技术细节题；行为题按 STAR（情境-任务-行动-结果）追问，关注岗位动机、协作与职业规划。",
}
DIFFICULTY_INSTRUCTIONS = {
    "basic": "基础面：优先考核心概念、常见用法和项目常规实现，追问不超过 1 层，不出偏题怪题。",
    "standard": "标准面：基础与项目深挖各半，结合回答追问 1-2 层。",
    "deep": "深挖面：侧重底层原理、性能与并发、故障排查和方案权衡，追问更深入，允许设置场景推演。",
}

INTERVIEW_DDL = """
CREATE TABLE IF NOT EXISTS interview_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT NOT NULL,
    report_id INTEGER DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'technical',
    difficulty TEXT NOT NULL DEFAULT 'standard',
    status TEXT NOT NULL DEFAULT 'in_progress',
    max_questions INTEGER DEFAULT 6,
    followup_count INTEGER DEFAULT 0,
    overall_json TEXT DEFAULT '',
    voice_engine TEXT DEFAULT 'classic',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    ended_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_is_student ON interview_sessions(student_id, id);
CREATE TABLE IF NOT EXISTS interview_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    question TEXT NOT NULL,
    question_type TEXT DEFAULT '',
    focus TEXT DEFAULT '',
    is_followup INTEGER DEFAULT 0,
    reaction TEXT DEFAULT '',
    answer_text TEXT DEFAULT '',
    duration_s REAL DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    feedback_json TEXT DEFAULT '',
    evaluation_json TEXT DEFAULT '',
    answer_source TEXT DEFAULT 'text',
    meta_json TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_it_session ON interview_turns(session_id, seq);
"""


class InterviewError(RuntimeError):
    """面试业务错误（可直接回显）。"""


class InterviewNotFound(InterviewError):
    pass


class InterviewForbidden(InterviewError):
    pass


def ensure_interview_tables(conn) -> None:
    conn.executescript(INTERVIEW_DDL)
    # 老库轻迁移：补新列（幂等）
    scols = {r[1] for r in conn.execute("PRAGMA table_info(interview_sessions)")}
    if "difficulty" not in scols:
        conn.execute("ALTER TABLE interview_sessions ADD COLUMN difficulty TEXT DEFAULT 'standard'")
    if "voice_engine" not in scols:
        conn.execute("ALTER TABLE interview_sessions ADD COLUMN voice_engine TEXT DEFAULT 'classic'")
    if "tts_meta_json" not in scols:
        conn.execute("ALTER TABLE interview_sessions ADD COLUMN tts_meta_json TEXT DEFAULT ''")
    tcols = {r[1] for r in conn.execute("PRAGMA table_info(interview_turns)")}
    if "skipped" not in tcols:
        conn.execute("ALTER TABLE interview_turns ADD COLUMN skipped INTEGER DEFAULT 0")
    if "feedback_json" not in tcols:
        conn.execute("ALTER TABLE interview_turns ADD COLUMN feedback_json TEXT DEFAULT ''")
    if "answer_source" not in tcols:
        conn.execute("ALTER TABLE interview_turns ADD COLUMN answer_source TEXT DEFAULT 'text'")
    if "meta_json" not in tcols:
        conn.execute("ALTER TABLE interview_turns ADD COLUMN meta_json TEXT DEFAULT ''")
    if "reaction" not in tcols:
        conn.execute("ALTER TABLE interview_turns ADD COLUMN reaction TEXT DEFAULT ''")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _mode_label(mode: str) -> str:
    return MODES.get(mode or "technical", "技术面")


def _difficulty_label(difficulty: str) -> str:
    return DIFFICULTIES.get(difficulty or "standard", "标准面")


def _rubric_prompt_text() -> str:
    lines = []
    for item in RUBRIC:
        anchors = "；".join(f"{lv['range']} {lv['desc']}" for lv in item["levels"])
        lines.append(f"- {item['dimension']}（{item['desc']}）：{anchors}")
    return "\n".join(lines)


def _safe_json(raw: str | None, default):
    try:
        return json.loads(raw or "")
    except (TypeError, ValueError):
        return default


# ---------- 上下文装载 ----------


def _load_context(student_id: int, job_code: str, report_id: int | None = None) -> dict:
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        srow = conn.execute(
            "SELECT id, name, profile_json FROM students WHERE id = ?", (int(student_id),)
        ).fetchone()
        jrow = conn.execute(
            "SELECT 职位编码, 职位名称, 公司全称, 职位描述, 所属行业 FROM jobs WHERE 职位编码 = ?",
            (job_code,),
        ).fetchone()
        prow = conn.execute(
            "SELECT portrait_json FROM job_portraits WHERE job_code = ?", (job_code,)
        ).fetchone()
        report = None
        if report_id:
            rrow = conn.execute(
                "SELECT id, student_id, job_code, content_json FROM reports WHERE id = ?",
                (int(report_id),),
            ).fetchone()
            if rrow is None:
                raise InterviewNotFound(f"报告不存在：{report_id}")
            if int(rrow["student_id"]) != int(student_id):
                raise InterviewForbidden("报告不属于当前学生，禁止用于面试")
            report = _safe_json(rrow["content_json"], {})
    finally:
        conn.close()
    if srow is None:
        raise InterviewNotFound(f"学生画像不存在：{student_id}")
    if jrow is None:
        raise InterviewNotFound(f"岗位不存在：{job_code}")
    profile = _safe_json(srow["profile_json"], {})
    portrait = _safe_json(prow["portrait_json"], {}) if prow is not None else {}
    match_result = {}
    try:
        from server.app.services.match_store import get_latest_match

        latest = get_latest_match(int(student_id), job_code)
        match_result = latest["result"] if latest else {}
    except Exception:  # noqa: BLE001 匹配缺失不阻塞面试
        match_result = {}
    return {
        "student_name": srow["name"] or f"学生 {student_id}",
        "profile": profile,
        "job": dict(jrow),
        "portrait": portrait,
        "match": match_result,
        "report": report or {},
    }


def _portrait_skills(portrait: dict) -> list[str]:
    items = portrait.get("专业技能") or portrait.get("专业技能要求") or []
    out = []
    for item in items[:10]:
        name = str(item).split("：", 1)[0].split(":", 1)[0].strip()
        if name and name not in out:
            out.append(name[:30])
    return out


def _context_prompt(ctx: dict, mode: str, difficulty: str = "standard") -> str:
    job = ctx["job"]
    profile = ctx["profile"]
    match = ctx.get("match") or {}
    skill_match = match.get("技能匹配") or {}
    projects = [str(p)[:120] for p in (profile.get("项目经历") or [])[:3]]
    internships = [str(p)[:120] for p in (profile.get("实习经历") or [])[:2]]
    skills = [str(p)[:60] for p in (profile.get("专业技能") or [])[:8]]
    report_goal = ""
    goal = (ctx.get("report") or {}).get("职业目标与路径") or {}
    if isinstance(goal, dict):
        report_goal = str(goal.get("目标岗位") or "")
    return (
        f"## 面试类型\n{_mode_label(mode)}（{mode}）｜{_difficulty_label(difficulty)}（{difficulty}）\n"
        f"{MODE_INSTRUCTIONS.get(mode, MODE_INSTRUCTIONS['technical'])}\n"
        f"{DIFFICULTY_INSTRUCTIONS.get(difficulty, DIFFICULTY_INSTRUCTIONS['standard'])}\n"
        f"## 目标岗位\n{job.get('职位名称', '')}｜{job.get('公司全称', '')}｜{job.get('所属行业', '')}\n"
        f"JD 摘录：{str(job.get('职位描述') or '')[:900]}\n"
        f"岗位画像技能：{json.dumps(_portrait_skills(ctx['portrait']), ensure_ascii=False)}\n"
        f"匹配命中技能：{json.dumps(skill_match.get('matched_skills', [])[:8], ensure_ascii=False)}\n"
        f"匹配缺失技能：{json.dumps(skill_match.get('missing_skills', [])[:8], ensure_ascii=False)}\n"
        f"## 学生画像（{ctx['student_name']}）\n"
        f"学历：{profile.get('学历', '')}｜专业：{profile.get('专业', '')}\n"
        f"专业技能：{json.dumps(skills, ensure_ascii=False)}\n"
        f"项目摘要：{json.dumps(projects, ensure_ascii=False)}\n"
        f"实习摘要：{json.dumps(internships, ensure_ascii=False)}\n"
        + (f"报告目标岗位：{report_goal}\n" if report_goal else "")
    )


OPENING_REACTION = "你好，我是今天的 AI 模拟面试官，我们开始吧。"
CLOSING_LINE = "好，今天的问题到这里，我先为你整理评估结果。"
FALLBACK_NEXT_REACTION = "好，我们继续下一题。"
FALLBACK_SKIP_REACTION = "没关系，这道题先跳过，我们换一个更基础的题。"

QUESTIONER_SYSTEM = (
    "你是面向计算机类大学生的 AI 模拟面试官，风格自然、克制、专业，像真实技术面试官一样对话，"
    "按给定面试类型、面试深度与目标岗位出题，一次只问一个问题。\n"
    "要求：\n"
    "1. reaction：先对上一题回答做一句口语化短回应（20-60字），必须引用学生回答中的真实内容，"
    "指出一个具体亮点或缺口，再自然引出下一题；不得空泛表扬、不得编造学生没说过的经历、不得报分数或透露评分标准。\n"
    "2. 首题没有上一题回答时，reaction 输出一句简短自然的开场白，体现 AI 模拟面试官身份，不夸张、不伪装真人。\n"
    "3. 上一题标记不会或回答明显薄弱时，reaction 先简短安抚/过渡，下一题换更基础的主题，不要连续施压。\n"
    "4. 问题具体、面向该岗位真实考察点；结合学生简历/技能与上一题回答追问细节，避免连续重复同一话题；"
    "不要输出答案、不要一次问多个问题。\n"
    "5. 题目类型 question_type 只能取：技术 / 项目 / 综合 / HR。\n"
    "6. focus 填写该题考察的技能或主题（尽量用标准技能名，如 Java、MySQL、Spring Boot、项目复盘）。\n"
    "7. 综合面以综合/HR/行为题为主；行为题围绕 STAR（情境-任务-行动-结果）追问；技术/项目题可要求按背景-难点-方案-结果-反思组织。\n"
    "8. 若标记 is_followup=true，必须是对上一题回答的追问；服务端有追问次数与总题数上限，达到上限或提示已用尽时必须换新主题，is_followup 必须为 false。\n"
    "只输出符合 schema 的 JSON 对象。"
)

FEEDBACK_SYSTEM = (
    "你是面试复盘教练。根据当前题目和学生回答，给出简短、具体、可执行的练习反馈。\n"
    "规则：\n"
    "1. comment 40-80 字，直接指出答得好与不好之处，不要空泛鼓励。\n"
    "2. hits 0-2 条，只写回答中确实出现的得分点，不得编造学生没说过的事实。\n"
    "3. missed 0-2 条，指出本题关键遗漏点（结合目标岗位与题目考察点）。\n"
    "4. tip 1 条，给出下一次回答可直接照做的结构建议；项目题提示按“背景-难点-方案-结果-反思”组织，行为题提示按 STAR 组织。\n"
    "5. 只输出符合 schema 的 JSON 对象。"
)

EVALUATOR_SYSTEM = (
    "你是面试评估员。根据整场问答，按固定 rubric 四维打分（0-100）：专业准确性、项目深度、表达结构、岗位契合度。\n"
    "评分锚点：\n" + _rubric_prompt_text() + "\n"
    "硬性规则：\n"
    "1. 每个维度必须给出 evidence_quote：从下方给出的作答原文中逐字复制一段连续片段（建议 10-30 字）作为评分依据，"
    "不得改写、增删字词或调整语序；语音转写可能缺少标点、数字写法不同，必须照抄原文对应文本，不要按记忆改写；"
    "evidence_turn 填对应题号 seq。\n"
    "2. 如果某个维度找不到作答原文依据（包括标记不会的题目），该维度 score 必须为 0 且 evidence_quote 为空，不得无依据打分。\n"
    "3. 岗位契合度评语必须指出对应目标岗位 JD 中的具体要求；strengths / weaknesses 要具体到回答内容。\n"
    "4. next_steps 给出可执行的改进与练习建议；weak_skills 只列需要补强的技能标准名（最多 5 个，例如 Java、MySQL、Spring Boot），没有则空数组。\n"
    "5. question_guidance 按题号逐题给出参考答法与关键得分点：reference_answer 给 3-5 句分点答法（项目题按背景-难点-方案-结果-反思，行为题按 STAR），"
    "key_points 给 2-4 条要点，sources 只能引用提供的知识库片段标题，不得编造来源；标记不会的题目也要给参考答法。\n"
    "6. 校准示例：若回答只复述概念且没有项目例证，专业准确性一般 60-70 分，项目深度不高于 60 分；"
    "若回答有完整流程与量化结果但缺少边界/权衡，专业准确性 75-85 分；不要因表达流畅而抬高内容分。\n"
    "7. 评分仅作练习反馈，不做真实录用决策；不得因题目难度或面试类型不同而偏离 rubric。只输出符合 schema 的 JSON 对象。"
)


def _format_history(turns: list[dict], clip: int = 600) -> str:
    lines = []
    for t in turns:
        if not (t.get("answer_text") or "").strip():
            continue
        follow = "（追问）" if t.get("is_followup") else ""
        lines.append(
            f"Q{t['seq']}{follow}［{t.get('question_type') or ''}·{t.get('focus') or ''}］：{t['question']}"
        )
        if t.get("skipped"):
            lines.append(f"A{t['seq']}：（标记不会，未作答）")
        else:
            lines.append(f"A{t['seq']}：{(t.get('answer_text') or '')[:clip]}")
    return "\n".join(lines) if lines else "（尚无已回答记录，这是开场第一题）"


def compose_spoken_text(reaction: str, question: str) -> str:
    """把面试官口语回应与题目拼成一段自然播报文本（reaction 为空时只播题目）。"""
    r = " ".join((reaction or "").split())
    q = " ".join((question or "").split())
    if not r:
        return q
    if r[-1] not in "。！？!?…":
        r += "。"
    return f"{r} {q}".strip() if q else r


def _adaptive_hint(turns: list[dict]) -> str:
    last = next(
        (t for t in reversed(turns) if (t.get("answer_text") or "").strip() or t.get("skipped")),
        None,
    )
    if last is None:
        return "开场题：reaction 写一句简短自然开场白，question 按面试深度正常出题，先让候选人进入状态。"
    if last.get("skipped"):
        return "上一题学生标记不会：reaction 先简短安抚过渡，下一题换更基础的主题，避免连续施压。"
    text = last.get("answer_text") or ""
    if len(text) < 60 or re.search(r"(不会|没做过|不清楚|忘了|不了解)", text):
        return "学生上一题回答较薄弱或表示不会：reaction 先简短安抚过渡，下一题降低单点难度或换更基础主题，避免连续施压。"
    if len(text) >= 150:
        return "学生上一题回答较充分：reaction 先点出一个具体亮点，并优先针对关键细节追问一层，或切换到更高阶的相关主题。"
    return "学生上一题回答长度适中：reaction 需引用回答中的具体内容，可按面试深度继续追问一层或切换相关主题。"


def _question_too_similar(question: str, history: list[str]) -> bool:
    """判断新题是否与历史题目高度重复（防止答偏后连续出同一题）。"""
    norm = re.sub(r"\s+", "", question or "")
    if len(norm) < 12:
        return False
    for prev in history:
        if not prev:
            continue
        if norm in prev or prev in norm:
            return True
        if SequenceMatcher(None, norm, prev).ratio() >= 0.82:
            return True
    return False


def _generate_question(
    ctx: dict,
    mode: str,
    difficulty: str,
    turns: list[dict],
    followup_used: int,
    max_questions: int,
) -> InterviewQuestion:
    asked = len(turns)
    at_cap = followup_used >= MAX_FOLLOWUPS
    last_answered = next(
        (t for t in reversed(turns) if (t.get("answer_text") or "").strip() or t.get("skipped")),
        None,
    )
    if last_answered is None:
        last_answer_text = "（这是开场第一题，没有上一题回答）"
    elif last_answered.get("skipped"):
        last_answer_text = "（学生标记不会，未作答）"
    else:
        last_answer_text = (last_answered.get("answer_text") or "")[:800]
    reaction_rule = (
        "这是开场第一题：reaction 输出一句 20-40 字自然开场白，体现 AI 模拟面试官身份，不夸张、不伪装真人。"
        if last_answered is None
        else "必须输出 20-60 字口语回应 reaction，引用上一题回答中的具体内容（一个亮点或缺口），再自然引出下一题；"
        "不得空泛表扬、不得编造学生没说过的经历、不得报分数或透露评分标准。"
    )
    hints = _portrait_skills(ctx.get("portrait") or {})[:5]
    last_focus = next((t.get("focus") for t in reversed(turns) if t.get("focus")), "")
    if last_focus:
        hints = [last_focus] + hints
    bank_items = suggest_questions(hints, [t["question"] for t in turns], limit=3)
    bank_text = ""
    if bank_items:
        bank_text = (
            "\n## 可参考的高频题（仅作考察点提示，需结合学生回答改写，不要原样照抄）\n"
            + "\n".join(f"- [{it['skill']}·{it['type']}] {it['question']}" for it in bank_items)
            + "\n"
        )
    cap_text = (
        "追问次数已用尽：下一题必须提出与前面不同主题的新题，is_followup 必须为 false。\n"
        if at_cap
        else f"若适合追问，可标记 is_followup=true（已使用追问 {followup_used} / {MAX_FOLLOWUPS}）。\n"
    )
    base_prompt = (
        _context_prompt(ctx, mode, difficulty)
        + f"\n## 面试进度\n已提问 {asked} / 最多 {max_questions} 题；已使用追问 {followup_used} / {MAX_FOLLOWUPS} 次。\n"
        + f"## 节奏建议\n{_adaptive_hint(turns)}\n"
        + f"## 上一题回答（用于生成 reaction）\n{last_answer_text}\n"
        + f"## reaction 要求\n{reaction_rule}\n"
        + cap_text
        + bank_text
        + "## 历史问答\n" + _format_history(turns) + "\n\n"
        + "## 输出\n请给出面试官口语回应与下一题，输出 JSON："
        + '{"reaction": str, "question": str, "question_type": "技术|项目|综合|HR", "focus": str, "is_followup": bool}'
    )
    question: InterviewQuestion | None = None
    history_questions = [
        re.sub(r"\s+", "", t.get("question") or "") for t in turns if (t.get("question") or "").strip()
    ]
    retry_reason = ""
    for attempt in range(3):
        prompt = base_prompt + retry_reason
        try:
            question, _meta = chat_json(
                prompt, InterviewQuestion, system=QUESTIONER_SYSTEM, temperature=0.4, thinking=False, cache=False
            )
        except Exception as exc:  # noqa: BLE001 LLM 失败转可提示错误
            raise InterviewError(f"面试出题失败：{exc}") from exc
        text = (question.question or "").strip()
        if not text:
            raise InterviewError("面试出题失败：模型返回空题目")
        if at_cap and bool(question.is_followup) and attempt < 2:
            retry_reason = "\n再次强调：追问次数已用尽，必须换新主题且 is_followup=false。"
            continue
        if len(history_questions) >= 2 and _question_too_similar(text, history_questions) and attempt < 2:
            retry_reason = (
                "\n你刚才出的题目与历史题目过于相似，学生可能被卡在同一题。"
                "必须换一个不同主题或不同考察点，is_followup 必须为 false，不要重复相似问法。"
            )
            continue
        if not (question.reaction or "").strip() and attempt < 2:
            retry_reason = (
                "\n你刚才没有输出 reaction。必须按 reaction 要求补上非空口语回应，再输出下一题。"
            )
            continue
        break
    assert question is not None
    qtype = (question.question_type or "").strip()
    if qtype not in QUESTION_TYPES:
        qtype = "综合" if mode == "general" else "技术"
    is_followup = bool(question.is_followup) and not at_cap
    reaction = " ".join((question.reaction or "").split())[:120]
    if not reaction:
        if last_answered is None:
            reaction = OPENING_REACTION
        elif last_answered.get("skipped"):
            reaction = FALLBACK_SKIP_REACTION
        else:
            reaction = FALLBACK_NEXT_REACTION
    return question.model_copy(update={
        "reaction": reaction,
        "question": (question.question or "").strip(),
        "question_type": qtype,
        "focus": (question.focus or "").strip()[:40],
        "is_followup": is_followup,
    })


def _generate_feedback(
    ctx: dict, mode: str, question: str, focus: str, answer: str, skipped: bool = False
) -> AnswerFeedback | None:
    """单题即时反馈：失败不阻塞作答（返回 None）。"""
    if skipped:
        return AnswerFeedback(
            comment="本题已标记为不会，评估时按依据不足处理。",
            hits=[],
            missed=["本题尚未作答"],
            tip="先搭出“是什么-为什么-怎么做”的框架，再对照结果页的参考答法复习。",
        )
    prompt = (
        _context_prompt(ctx, mode)
        + f"\n## 当前题目\n考察：{focus or '综合'}\n{question}\n"
        + f"## 学生回答\n{(answer or '')[:2000]}\n\n"
        + "## 输出\n输出 JSON："
        + '{"comment": str, "hits": [str], "missed": [str], "tip": str}'
    )
    try:
        fb, _meta = chat_json(
            prompt, AnswerFeedback, system=FEEDBACK_SYSTEM, temperature=0.2, thinking=False, cache=False
        )
    except Exception:  # noqa: BLE001 反馈失败不影响主流程
        return None
    return AnswerFeedback(
        comment=(fb.comment or "").strip()[:240],
        hits=[str(x).strip()[:120] for x in (fb.hits or []) if str(x).strip()][:2],
        missed=[str(x).strip()[:120] for x in (fb.missed or []) if str(x).strip()][:2],
        tip=(fb.tip or "").strip()[:240],
    )


# ---------- 会话读取与会话串行化 ----------


def _turn_rows(conn, session_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, seq, question, question_type, focus, is_followup, reaction, answer_text, duration_s,"
        " skipped, feedback_json, answer_source, created_at"
        " FROM interview_turns WHERE session_id = ? ORDER BY seq, id",
        (int(session_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def _get_session_row(session_id: int) -> dict | None:
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        row = conn.execute("SELECT * FROM interview_sessions WHERE id = ?", (int(session_id),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def _require_owned(session_id: int, student_id: int) -> dict:
    session = _get_session_row(session_id)
    if session is None:
        raise InterviewNotFound(f"面试会话不存在：{session_id}")
    if int(session["student_id"]) != int(student_id):
        raise InterviewForbidden("面试会话不属于当前学生，禁止访问")
    return session


def _turn_payload(t: dict, include_answer: bool = True) -> dict:
    item = {
        "seq": t["seq"],
        "reaction": t.get("reaction") or "",
        "question": t["question"],
        "question_type": t["question_type"],
        "focus": t["focus"],
        "is_followup": bool(t["is_followup"]),
        "duration_s": t["duration_s"],
        "skipped": bool(t.get("skipped")),
        "answer_source": t.get("answer_source") or "text",
    }
    if include_answer:
        item["answer_text"] = t["answer_text"]
        item["feedback"] = _safe_json(t.get("feedback_json"), None)
    return item


def session_payload(session_id: int, student_id: int) -> dict:
    session = _require_owned(session_id, student_id)
    conn = get_conn()
    try:
        turns = _turn_rows(conn, session_id)
        job = conn.execute(
            "SELECT 职位名称, 公司全称 FROM jobs WHERE 职位编码 = ?", (session["job_code"],)
        ).fetchone()
    finally:
        conn.close()
    answered = sum(1 for t in turns if (t.get("answer_text") or "").strip())
    current = next((t for t in turns if not (t.get("answer_text") or "").strip()), None)
    evaluation = _safe_json(session.get("overall_json"), None) if session.get("overall_json") else None
    difficulty = session.get("difficulty") or "standard"
    return {
        "session_id": session["id"],
        "student_id": session["student_id"],
        "job_code": session["job_code"],
        "职位名称": job["职位名称"] if job else session["job_code"],
        "公司全称": (job["公司全称"] if job else "") or "",
        "report_id": session.get("report_id") or None,
        "mode": session["mode"],
        "mode_label": _mode_label(session["mode"]),
        "difficulty": difficulty,
        "difficulty_label": _difficulty_label(difficulty),
        "status": session["status"],
        "max_questions": session.get("max_questions") or MAX_QUESTIONS,
        "followup_count": session.get("followup_count") or 0,
        "voice_engine": session.get("voice_engine") or "classic",
        "created_at": session["created_at"],
        "ended_at": session.get("ended_at") or "",
        "turns": [_turn_payload(t) for t in turns],
        "current_question": (
            _turn_payload(current, include_answer=False) if current else None
        ),
        "progress": {"answered": answered, "total": session.get("max_questions") or MAX_QUESTIONS},
        "evaluation": evaluation,
        "rubric": RUBRIC,
        "overall_rule": OVERALL_RULE,
    }


# ---------- 创建会话 / 提交回答 / 下一题 ----------


def create_session(
    student_id: int,
    job_code: str,
    mode: str = "technical",
    report_id: int | None = None,
    difficulty: str = "standard",
) -> dict:
    if mode not in MODES:
        raise InterviewError(f"不支持的面试类型：{mode}")
    if difficulty not in DIFFICULTIES:
        raise InterviewError(f"不支持的面试深度：{difficulty}")
    ctx = _load_context(student_id, job_code, report_id)
    question = _generate_question(ctx, mode, difficulty, [], 0, MAX_QUESTIONS)
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        cur = conn.execute(
            "INSERT INTO interview_sessions"
            " (student_id, job_code, report_id, mode, difficulty, status, max_questions, followup_count)"
            " VALUES (?, ?, ?, ?, ?, 'in_progress', ?, 0)",
            (int(student_id), job_code, int(report_id or 0), mode, difficulty, MAX_QUESTIONS),
        )
        session_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO interview_turns (session_id, seq, question, question_type, focus, is_followup, reaction)"
            " VALUES (?, 1, ?, ?, ?, 0, ?)",
            (session_id, question.question, question.question_type, question.focus, question.reaction),
        )
        conn.commit()
    finally:
        conn.close()
    return session_payload(session_id, student_id)


def _insert_next_turn(session: dict, student_id: int) -> dict:
    ctx = _load_context(student_id, session["job_code"], session.get("report_id") or None)
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        turns = _turn_rows(conn, session["id"])
    finally:
        conn.close()
    max_questions = session.get("max_questions") or MAX_QUESTIONS
    followup_used = session.get("followup_count") or 0
    difficulty = session.get("difficulty") or "standard"
    q = _generate_question(ctx, session["mode"], difficulty, turns, followup_used, max_questions)
    # 并发/重试保护：生成期间若已有待答题或已答满，不再插入新题
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        latest = _turn_rows(conn, session["id"])
        answered = sum(1 for t in latest if (t.get("answer_text") or "").strip())
        last_pending = bool(latest) and not (latest[-1].get("answer_text") or "").strip()
        if last_pending or answered >= max_questions:
            conn.rollback()
        else:
            row = conn.execute(
                "SELECT followup_count FROM interview_sessions WHERE id = ?", (session["id"],)
            ).fetchone()
            used_now = int(row["followup_count"] or 0) if row is not None else followup_used
            is_followup = bool(q.is_followup) and used_now < MAX_FOLLOWUPS
            next_seq = max((t["seq"] for t in latest), default=0) + 1
            conn.execute(
                "INSERT INTO interview_turns (session_id, seq, question, question_type, focus, is_followup, reaction)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session["id"], next_seq, q.question, q.question_type, q.focus, 1 if is_followup else 0, q.reaction),
            )
            if is_followup:
                conn.execute(
                    "UPDATE interview_sessions SET followup_count = followup_count + 1 WHERE id = ?",
                    (session["id"],),
                )
            conn.commit()
    finally:
        conn.close()
    return session_payload(session["id"], student_id)


def ensure_next_question(session_id: int, student_id: int) -> dict:
    """若当前轮已有回答且未达总题数、尚无待答题，则补生成下一题（断线恢复/重试用）。"""
    session = _require_owned(session_id, student_id)
    if session["status"] != "in_progress":
        raise InterviewError("面试会话已结束")
    conn = get_conn()
    try:
        turns = _turn_rows(conn, session_id)
    finally:
        conn.close()
    if turns and not (turns[-1].get("answer_text") or "").strip():
        return session_payload(session_id, student_id)
    answered = sum(1 for t in turns if (t.get("answer_text") or "").strip())
    if answered >= (session.get("max_questions") or MAX_QUESTIONS):
        return session_payload(session_id, student_id)
    return _insert_next_turn(session, student_id)


def _load_feedback_context(session: dict, student_id: int) -> dict | None:
    try:
        return _load_context(student_id, session["job_code"], session.get("report_id") or None)
    except Exception:  # noqa: BLE001 上下文缺失不阻塞反馈/作答
        return None


def _store_feedback(turn_id: int, feedback: AnswerFeedback | None) -> None:
    if feedback is None:
        return
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute(
            "UPDATE interview_turns SET feedback_json = ? WHERE id = ?",
            (json.dumps(feedback.model_dump(), ensure_ascii=False), int(turn_id)),
        )
        conn.commit()
    finally:
        conn.close()


def skipped_feedback() -> AnswerFeedback:
    """标记不会时的确定性反馈（经典模式与实时通话共用）。"""
    return AnswerFeedback(
        comment="本题已标记为不会，评估时按依据不足处理。",
        hits=[],
        missed=["本题尚未作答"],
        tip="先搭出“是什么-为什么-怎么做”的框架，再对照结果页的参考答法复习。",
    )


def save_answer_core(
    session_id: int,
    student_id: int,
    answer_text: str,
    duration_s: float = 0,
    skipped: bool = False,
    question_seq: int | None = None,
    answer_source: str = "text",
    meta: dict | None = None,
) -> dict:
    """原子保存本轮回答（不含反馈与下一题生成），供经典接口与实时通话编排器复用。

    返回 {"session": 会话行, "turn": 被回答的题目行, "answered_before": int, "max_questions": int}。
    """
    session = _require_owned(session_id, student_id)
    if session["status"] != "in_progress":
        raise InterviewError("面试会话已结束，不能继续作答")
    answer = (answer_text or "").strip()
    if not answer and not skipped:
        raise InterviewError("回答不能为空")
    stored_answer = SKIPPED_ANSWER if skipped else answer
    # 原子抢占当前待答题：两个标签页同时提交时只允许一个成功，避免重复出题/串题
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        turns = _turn_rows(conn, session_id)
        pending = next((t for t in turns if not (t.get("answer_text") or "").strip()), None)
        if pending is None:
            conn.rollback()
            raise InterviewError("当前没有待回答的问题（请刷新会话或调用下一题）")
        if question_seq is not None and int(pending["seq"]) != int(question_seq):
            conn.rollback()
            raise InterviewError("题目已更新，请刷新会话后重新提交")
        answered_before = sum(1 for t in turns if (t.get("answer_text") or "").strip())
        conn.execute(
            "UPDATE interview_turns SET answer_text = ?, duration_s = ?, skipped = ?, feedback_json = '',"
            " answer_source = ?, meta_json = ? WHERE id = ?",
            (
                stored_answer,
                float(duration_s or 0),
                1 if skipped else 0,
                str(answer_source or "text")[:20],
                json.dumps(meta or {}, ensure_ascii=False),
                pending["id"],
            ),
        )
        conn.commit()
        pending_turn = dict(pending)
    finally:
        conn.close()
    return {
        "session": session,
        "turn": pending_turn,
        "answered_before": answered_before,
        "max_questions": session.get("max_questions") or MAX_QUESTIONS,
    }


def update_voice_engine(session_id: int, engine: str) -> None:
    """记录会话实际使用的语音引擎（classic / cascaded），供审计。"""
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute(
            "UPDATE interview_sessions SET voice_engine = ? WHERE id = ?",
            (str(engine or "classic")[:20], int(session_id)),
        )
        conn.commit()
    finally:
        conn.close()


def record_tts_meta(session_id: int, seq: int, info: dict) -> None:
    """记录每道题的 TTS 实际音色/回退信息（内部审计，不展示给学生）。"""
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        row = conn.execute(
            "SELECT tts_meta_json FROM interview_sessions WHERE id = ?", (int(session_id),)
        ).fetchone()
        data = _safe_json(row["tts_meta_json"] if row is not None else "", {})
        if not isinstance(data, dict):
            data = {}
        data[str(int(seq))] = dict(info or {})
        conn.execute(
            "UPDATE interview_sessions SET tts_meta_json = ? WHERE id = ?",
            (json.dumps(data, ensure_ascii=False), int(session_id)),
        )
        conn.commit()
    finally:
        conn.close()


def submit_answer(
    session_id: int,
    student_id: int,
    answer_text: str,
    duration_s: float = 0,
    skipped: bool = False,
    want_feedback: bool = True,
    question_seq: int | None = None,
) -> dict:
    saved = save_answer_core(
        session_id,
        student_id,
        answer_text,
        duration_s=duration_s,
        skipped=skipped,
        question_seq=question_seq,
        answer_source="text",
    )
    session = saved["session"]
    pending_turn = saved["turn"]
    answered_before = saved["answered_before"]
    answer = (answer_text or "").strip()
    # 单题即时反馈（失败不阻塞作答）
    feedback: AnswerFeedback | None = None
    if want_feedback or skipped:
        if skipped:
            feedback = skipped_feedback()
        else:
            ctx = _load_feedback_context(session, student_id)
            if ctx is not None:
                feedback = _generate_feedback(
                    ctx,
                    session["mode"],
                    pending_turn.get("question") or "",
                    pending_turn.get("focus") or "",
                    answer,
                    skipped=False,
                )
        _store_feedback(pending_turn["id"], feedback)
    feedback_payload = feedback.model_dump() if feedback is not None else None
    answered = answered_before + 1
    max_questions = saved["max_questions"]
    if answered >= max_questions:
        payload = session_payload(session_id, student_id)
        return {"finished": True, "next_question": None, "session": payload, "feedback": feedback_payload}
    # 同一 answer 流程内生成下一题；LLM 失败时本次回答已保存，返回最新会话 + 提示，
    # 前端可展示「生成下一题」按钮（调用 /next）重试，避免重复提交已回答问题
    try:
        payload = ensure_next_question(session_id, student_id)
    except InterviewError as exc:
        payload = session_payload(session_id, student_id)
        return {
            "finished": False,
            "next_question": None,
            "session": payload,
            "feedback": feedback_payload,
            "warning": f"回答已保存，但下一题生成失败：{exc}",
        }
    return {
        "finished": False,
        "next_question": payload["current_question"],
        "session": payload,
        "feedback": feedback_payload,
    }


# ---------- 语音转写 ----------


def transcribe_answer_audio(session_id: int, student_id: int, filename: str, data: bytes) -> str:
    """临时文件识别后立即删除，不保存任何音频；仅返回转写文本。"""
    session = _require_owned(session_id, student_id)
    if session["status"] != "in_progress":
        raise InterviewError("面试已结束，不能继续录音")
    if not data:
        raise InterviewError("录音文件为空")
    if len(data) > MAX_AUDIO_BYTES:
        raise InterviewError(f"录音文件过大（单轮不超过 {MAX_AUDIO_SECONDS} 秒），请精简回答后重试")
    suffix = Path(filename or "audio.wav").suffix.lower() or ".wav"
    if suffix != ".wav":
        raise InterviewError("仅支持 WAV 格式录音（请使用页面内录音按钮）")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            with wave.open(tmp_path, "rb") as wf:
                if wf.getnchannels() != 1:
                    raise InterviewError("仅支持单声道 WAV 录音（请使用页面内录音按钮）")
                rate = wf.getframerate() or 0
                frames = wf.getnframes()
                if rate > 0 and frames / float(rate) > MAX_AUDIO_SECONDS + 0.5:
                    raise InterviewError(f"录音时长超过 {MAX_AUDIO_SECONDS} 秒，请精简回答后重试")
        except InterviewError:
            raise
        except Exception as exc:  # noqa: BLE001 非法 WAV 头
            raise InterviewError("录音文件格式无法解析（仅支持 WAV）") from exc
        try:
            return transcribe_audio_file(tmp_path)
        except SpeechError as exc:
            raise InterviewError(str(exc)) from exc
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)


# ---------- 结束评估 ----------


_EVIDENCE_PUNCT_RE = re.compile(r"[\s,，.。;；:：!！?？、\"“”'‘’`~\-—_/\\|()（）\[\]【】{}《》<>…·]+")


def _norm_evidence(text: str) -> str:
    """证据引用匹配归一化：忽略空白与标点差异（语音转写常缺标点），但保留逐字连续内容约束。"""
    return _EVIDENCE_PUNCT_RE.sub("", text or "").lower()


def _fallback_evidence(comment: str, answers: dict[int, str]) -> tuple[str, int] | tuple[None, None]:
    """模型未给逐字引用时的降级依据：按评语与作答句子的字符二元组重合度选最相关原句。"""
    comment_norm = _norm_evidence(comment)
    if len(comment_norm) < 4:
        return None, None
    comment_pairs = {comment_norm[i:i + 2] for i in range(len(comment_norm) - 1)}
    best_score, best_quote, best_seq = 0.0, None, None
    for seq, text in answers.items():
        for sentence in re.split(r"[。；;！!？?\n]", text or ""):
            sentence = sentence.strip()
            norm = _norm_evidence(sentence)
            if len(norm) < 6:
                continue
            pairs = {norm[i:i + 2] for i in range(len(norm) - 1)}
            if not pairs:
                continue
            overlap = len(comment_pairs & pairs) / min(len(comment_pairs), len(pairs))
            if overlap > best_score:
                best_score, best_quote, best_seq = overlap, sentence[:80], seq
    if best_quote and best_score >= 0.04:
        return best_quote, int(best_seq)
    return None, None


def _normalize_weak_skills(skills: list[str]) -> tuple[list[str], list[str]]:
    """薄弱技能归一：命中词表进 weak_skills，未命中进 unmapped（不污染统计口径）。"""
    matcher = get_matcher()
    out: list[str] = []
    unmapped: list[str] = []
    for raw in skills or []:
        text = str(raw or "").strip()
        if not text:
            continue
        normalized = matcher.match_name(text)
        if not normalized:
            hits = matcher.scan(text)
            # 多个候选时取更具体的技能名（更长者优先），避免“前端性能优化”被模糊吞掉
            normalized = max(hits, key=len) if hits else None
        if normalized:
            if normalized not in out:
                out.append(normalized)
        else:
            short = text[:20]
            if short not in unmapped:
                unmapped.append(short)
    return out[:6], unmapped[:5]


def _normalize_guidance(
    raw_items: list[QuestionGuidance], turns: list[dict], allowed_titles: set[str]
) -> list[QuestionGuidance]:
    turn_seqs = {int(t["seq"]) for t in turns}
    out: list[QuestionGuidance] = []
    seen: set[int] = set()
    for g in raw_items or []:
        try:
            seq = int(g.seq)
        except (TypeError, ValueError):
            continue
        if seq not in turn_seqs or seq in seen:
            continue
        reference = (g.reference_answer or "").strip()[:800]
        if not reference:
            continue
        key_points = [str(x).strip()[:120] for x in (g.key_points or []) if str(x).strip()][:5]
        sources = [
            str(s).strip() for s in (g.sources or [])
            if str(s).strip() and str(s).strip() in allowed_titles
        ]
        seen.add(seq)
        out.append(QuestionGuidance(
            seq=seq,
            reference_answer=reference,
            key_points=key_points,
            sources=sources[:3],
        ))
    out.sort(key=lambda x: x.seq)
    return out


def _normalize_evaluation(
    raw: InterviewEvaluation, turns: list[dict], allowed_titles: set[str] | None = None
) -> tuple[InterviewEvaluation, list[str]]:
    """校验评估引用并补全四维；overall 由四维均值确定性计算；规范薄弱技能与逐题参考。"""
    answers = {
        t["seq"]: (t.get("answer_text") or "")
        for t in turns
        if (t.get("answer_text") or "").strip() and not t.get("skipped")
    }
    normalized_answers = {seq: _norm_evidence(text) for seq, text in answers.items()}
    by_dim: dict[str, DimensionEvaluation] = {}
    for dim in raw.dimensions:
        name = (dim.dimension or "").strip()
        if name in DIMENSIONS and name not in by_dim:
            by_dim[name] = dim
    out_dims: list[DimensionEvaluation] = []
    warnings: list[str] = []
    for name in DIMENSIONS:
        dim = by_dim.get(name)
        if dim is None:
            out_dims.append(DimensionEvaluation(
                dimension=name, score=0, comment="模型未返回该维度评估，按依据不足记 0 分",
                evidence_quote="", evidence_turn=0, evidence_valid=False,
            ))
            continue
        quote = (dim.evidence_quote or "").strip()
        quote_norm = _norm_evidence(quote)
        matched_seq = None
        if quote_norm:
            candidates = []
            if dim.evidence_turn in answers:
                candidates.append(dim.evidence_turn)
            candidates.extend(seq for seq in answers if seq not in candidates)
            for seq in candidates:
                if quote_norm in normalized_answers.get(seq, ""):
                    matched_seq = seq
                    break
        score = max(0, min(100, int(dim.score)))
        fallback_note = ""
        if matched_seq is None and not quote_norm and answers and score > 0:
            # 模型漏写引用时按评语与有效作答匹配回填依据，避免合法维度被误判 0 分；
            # 非空但编造的引用仍严格判 0 分。
            fb_quote, fb_seq = _fallback_evidence(dim.comment or "", answers)
            if fb_quote and fb_seq:
                matched_seq = fb_seq
                quote = fb_quote
                fallback_note = "（模型未提供逐字引用，已按评语与有效作答匹配回填依据）"
        if matched_seq is None:
            out_dims.append(DimensionEvaluation(
                dimension=name, score=0,
                comment=("依据不足（引用未在有效作答原文中找到），按 0 分处理。" + (dim.comment or "")).strip(),
                evidence_quote="", evidence_turn=0, evidence_valid=False,
            ))
            warnings.append(f"维度「{name}」的评估引用未命中有效作答原文，已按依据不足记 0 分")
        else:
            out_dims.append(DimensionEvaluation(
                dimension=name, score=score, comment=(dim.comment or "") + fallback_note,
                evidence_quote=quote, evidence_turn=matched_seq, evidence_valid=True,
            ))
            if fallback_note:
                warnings.append(f"维度「{name}」未提供逐字引用，已按评语与有效作答匹配回填依据")
    overall = int(sum(d.score for d in out_dims) / len(out_dims) + 0.5)
    weak_skills, unmapped = _normalize_weak_skills(raw.weak_skills)
    guidance = _normalize_guidance(raw.question_guidance, turns, allowed_titles or set())
    evaluation = InterviewEvaluation(
        dimensions=out_dims,
        overall_score=overall,
        summary=raw.summary or "",
        strengths=raw.strengths or [],
        weaknesses=raw.weaknesses or [],
        weak_skills=weak_skills,
        weak_skills_unmapped=unmapped,
        next_steps=raw.next_steps or [],
        question_guidance=guidance,
    )
    return evaluation, warnings


def finish_session(session_id: int, student_id: int) -> dict:
    session = _require_owned(session_id, student_id)
    if session["status"] == "finished" and session.get("overall_json"):
        return session_payload(session_id, student_id)
    if session["status"] != "in_progress":
        raise InterviewError("面试会话状态异常，无法评估")
    conn = get_conn()
    try:
        all_turns = _turn_rows(conn, session_id)
    finally:
        conn.close()
    valid_turns = [
        t for t in all_turns
        if (t.get("answer_text") or "").strip() and not t.get("skipped")
    ]
    if not valid_turns:
        raise InterviewError("还没有任何有效作答，无法生成评估")
    ctx = _load_context(student_id, session["job_code"], session.get("report_id") or None)
    qa_lines = []
    for t in all_turns:
        if not (t.get("answer_text") or "").strip():
            continue
        qa_lines.append(
            f"第{t['seq']}题［{t.get('question_type') or ''}·{t.get('focus') or ''}］：{t['question']}\n"
            + (
                f"学生回答：{SKIPPED_ANSWER}"
                if t.get("skipped")
                else f"学生回答：{(t.get('answer_text') or '')[:ANSWER_MAX_CHARS]}"
            )
        )
    # P2：按岗位技能与题目主题检索本地知识库，作为参考答案依据来源
    query_parts = [
        ctx["job"].get("职位名称") or "",
        " ".join(_portrait_skills(ctx["portrait"])[:8]),
        " ".join(str(t.get("focus") or "") for t in all_turns),
        " ".join(str(t.get("question") or "")[:60] for t in all_turns),
    ]
    excerpts = retrieve_knowledge(" ".join(query_parts), top_k=4)
    allowed_titles = {e["title"] for e in excerpts}
    knowledge_text = ""
    if excerpts:
        knowledge_text = (
            "\n## 可引用的知识库片段（sources 只能引用以下标题）\n"
            + "\n".join(f"【{e['title']} · {e['section']}】{e['text']}" for e in excerpts)
            + "\n"
        )
    prompt = (
        _context_prompt(ctx, session["mode"], session.get("difficulty") or "standard")
        + "\n## 本场问答\n" + "\n\n".join(qa_lines)
        + knowledge_text
        + "\n## 输出\n输出 JSON："
        + '{"dimensions": [{"dimension": "专业准确性|项目深度|表达结构|岗位契合度", "score": int, '
        + '"comment": str, "evidence_quote": str, "evidence_turn": int}], "overall_score": int, '
        + '"summary": str, "strengths": [str], "weaknesses": [str], "weak_skills": [str], "next_steps": [str], '
        + '"question_guidance": [{"seq": int, "reference_answer": str, "key_points": [str], "sources": [str]}]}'
        + f"\n注意：evidence_turn 必须是 1-{max(t['seq'] for t in all_turns)} 的题号且 evidence_quote 逐字来自该题学生有效回答；"
        + "标记不会的题目不得作为 evidence 依据；question_guidance 要覆盖每个题号，参考答法可对照知识库但不要编造来源。"
    )
    try:
        raw_eval, _meta = chat_json(
            prompt, InterviewEvaluation, system=EVALUATOR_SYSTEM, temperature=0.2, thinking=False, cache=False
        )
    except Exception as exc:  # noqa: BLE001
        raise InterviewError(f"面试评估生成失败：{exc}") from exc
    evaluation, warnings = _normalize_evaluation(raw_eval, all_turns, allowed_titles)
    overall = evaluation.model_dump()
    overall["warnings"] = warnings
    overall["rubric"] = RUBRIC
    overall["overall_rule"] = OVERALL_RULE
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute(
            "UPDATE interview_sessions SET status = 'finished', overall_json = ?,"
            " ended_at = datetime('now', 'localtime') WHERE id = ?",
            (json.dumps(overall, ensure_ascii=False), session_id),
        )
        conn.commit()
    finally:
        conn.close()
    return session_payload(session_id, student_id)


# ---------- 历史 / 薄弱技能 / 级联删除 / 导出辅助 ----------


def list_sessions(student_id: int) -> list[dict]:
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        rows = conn.execute(
            "SELECT s.id, s.job_code, s.mode, s.difficulty, s.status, s.created_at, s.ended_at, s.overall_json,"
            " j.职位名称, j.公司全称,"
            " (SELECT COUNT(*) FROM interview_turns t WHERE t.session_id = s.id) AS turn_count,"
            " (SELECT COUNT(*) FROM interview_turns t WHERE t.session_id = s.id AND t.answer_text != '') AS answered,"
            " (SELECT COUNT(*) FROM interview_turns t WHERE t.session_id = s.id AND t.skipped = 1) AS skipped_count"
            " FROM interview_sessions s LEFT JOIN jobs j ON j.职位编码 = s.job_code"
            " WHERE s.student_id = ? ORDER BY s.id DESC",
            (int(student_id),),
        ).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        overall = _safe_json(r["overall_json"], {})
        dims = {}
        for d in overall.get("dimensions") or []:
            if isinstance(d, dict) and d.get("dimension"):
                dims[str(d["dimension"])] = d.get("score")
        difficulty = r["difficulty"] or "standard"
        items.append({
            "session_id": r["id"],
            "job_code": r["job_code"],
            "职位名称": r["职位名称"] or r["job_code"],
            "公司全称": r["公司全称"] or "",
            "mode": r["mode"],
            "mode_label": _mode_label(r["mode"]),
            "difficulty": difficulty,
            "difficulty_label": _difficulty_label(difficulty),
            "status": r["status"],
            "created_at": r["created_at"],
            "ended_at": r["ended_at"] or "",
            "answered": r["answered"] or 0,
            "turn_count": r["turn_count"] or 0,
            "skipped_count": r["skipped_count"] or 0,
            "overall_score": overall.get("overall_score"),
            "dimension_scores": dims,
            "weak_skills": overall.get("weak_skills") or [],
            "weak_skills_unmapped": overall.get("weak_skills_unmapped") or [],
        })
    return items


def latest_weak_skills_with_meta(
    student_id: int, job_code: str | None = None
) -> tuple[list[str], dict | None]:
    """最近一次已完成面试的薄弱技能 + 场次元数据（供计划来源留痕）。"""
    if not job_code:
        return [], None
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        row = conn.execute(
            "SELECT id, overall_json, ended_at, created_at FROM interview_sessions"
            " WHERE student_id = ? AND job_code = ? AND status = 'finished' AND overall_json != ''"
            " ORDER BY id DESC LIMIT 1",
            (int(student_id), job_code),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return [], None
    data = _safe_json(row["overall_json"], {}) or {}
    skills = [str(s) for s in (data.get("weak_skills") or []) if str(s).strip()]
    meta = {
        "id": int(row["id"]),
        "time": row["ended_at"] or row["created_at"] or "",
    }
    return skills, meta


def latest_weak_skills(student_id: int, job_code: str | None = None) -> list[str]:
    """最近一次已完成面试的薄弱技能（标准化后；供成长计划播种读取）。"""
    skills, _ = latest_weak_skills_with_meta(student_id, job_code)
    return skills


def session_weak_skills(session_id: int, student_id: int) -> dict:
    """按场次读取已完成面试的薄弱技能与待归类项（校验归属与完成状态）。"""
    session = _require_owned(session_id, student_id)
    if session.get("status") != "finished" or not (session.get("overall_json") or "").strip():
        raise InterviewError("面试尚未完成评估，无法加入成长计划")
    data = _safe_json(session.get("overall_json"), {}) or {}
    return {
        "session_id": int(session["id"]),
        "student_id": int(session["student_id"]),
        "job_code": session.get("job_code") or "",
        "weak_skills": [str(s) for s in (data.get("weak_skills") or []) if str(s).strip()],
        "weak_skills_unmapped": [
            str(s) for s in (data.get("weak_skills_unmapped") or []) if str(s).strip()
        ],
        "overall_score": data.get("overall_score"),
        "time": session.get("ended_at") or session.get("created_at") or "",
    }


def delete_session(session_id: int, student_id: int) -> dict:
    """删除单条面试记录（归属校验 + 级联删除轮次）。"""
    _require_owned(session_id, student_id)
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute("DELETE FROM interview_turns WHERE session_id = ?", (int(session_id),))
        conn.execute(
            "DELETE FROM interview_sessions WHERE id = ? AND student_id = ?",
            (int(session_id), int(student_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return {"deleted": int(session_id)}


def delete_interview_by_student(student_id: int) -> None:
    conn = get_conn()
    try:
        ensure_interview_tables(conn)
        conn.execute(
            "DELETE FROM interview_turns WHERE session_id IN"
            " (SELECT id FROM interview_sessions WHERE student_id = ?)",
            (int(student_id),),
        )
        conn.execute("DELETE FROM interview_sessions WHERE student_id = ?", (int(student_id),))
        conn.commit()
    finally:
        conn.close()
