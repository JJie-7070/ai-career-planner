# -*- coding: utf-8 -*-
"""模拟面试 Pydantic 模型（阶段 D + 升级）：出题、单题反馈、评估与 API 请求体。"""

from pydantic import BaseModel, Field


class InterviewQuestion(BaseModel):
    """面试官下一题输出（LLM 结构化校验）。"""

    reaction: str = Field(default="", description="面试官对上一题回答的口语短回应（首题为简短开场白，20-60字）")
    question: str = Field(description="面试问题文本，一次只问一个问题")
    question_type: str = Field(default="技术", description="题目类型：技术 / 项目 / 综合 / HR")
    focus: str = Field(default="", description="考察主题或技能（尽量使用标准技能名，供薄弱项映射）")
    is_followup: bool = Field(default=False, description="是否是对上一题的追问")


class AnswerFeedback(BaseModel):
    """单题即时反馈（P1）：具体、简短、可执行。"""

    comment: str = Field(default="", description="40-80 字总体点评")
    hits: list[str] = Field(default_factory=list, description="回答中已有的得分点（0-2 条）")
    missed: list[str] = Field(default_factory=list, description="本题关键遗漏点（0-2 条）")
    tip: str = Field(default="", description="下次回答可执行的一条建议")


class DimensionEvaluation(BaseModel):
    """单维度评估（必须可追溯到作答原文）。"""

    dimension: str = Field(description="维度：专业准确性 / 项目深度 / 表达结构 / 岗位契合度")
    score: int = Field(ge=0, le=100, description="0-100 分")
    comment: str = Field(default="", description="评语")
    evidence_quote: str = Field(default="", description="学生作答原文摘录（逐字引用，不得改写）")
    evidence_turn: int = Field(default=0, description="引用对应的题号 seq")
    evidence_valid: bool = Field(default=True, description="引用是否经服务端校验命中作答原文")


class QuestionGuidance(BaseModel):
    """单题参考答案与要点（P1/P2，结果页与导出使用）。"""

    seq: int = Field(default=0, description="题号 seq")
    reference_answer: str = Field(default="", description="参考答法（分点、可直接模仿练习）")
    key_points: list[str] = Field(default_factory=list, description="本题关键得分点")
    sources: list[str] = Field(default_factory=list, description="参考依据来源（仅限提供的知识库标题）")


class InterviewEvaluation(BaseModel):
    """整场面试评估（LLM 输出结构）。"""

    dimensions: list[DimensionEvaluation] = Field(default_factory=list)
    overall_score: int = Field(default=0, ge=0, le=100)
    summary: str = ""
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    weak_skills: list[str] = Field(default_factory=list)
    weak_skills_unmapped: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    question_guidance: list[QuestionGuidance] = Field(default_factory=list)


class InterviewCreateRequest(BaseModel):
    student_id: int
    job_code: str = Field(min_length=1)
    report_id: int | None = None
    mode: str = Field(default="technical", description="technical（技术面）/ general（综合面）")
    difficulty: str = Field(default="standard", description="basic（基础）/ standard（标准）/ deep（深挖）")


class InterviewAnswerRequest(BaseModel):
    answer_text: str = Field(default="", max_length=4000)
    duration_s: float = Field(default=0, ge=0, le=3600)
    skipped: bool = Field(default=False, description="标记本题不会/跳过")
    want_feedback: bool = Field(default=True, description="是否生成本题即时反馈（多一次 AI 调用）")
    question_seq: int | None = Field(default=None, description="所回答题号（防止旧页面重复提交串题）")


class RealtimeClientEvent(BaseModel):
    """实时通话客户端控制事件（音频帧走二进制帧，不经过本模型）。"""

    event: str = Field(max_length=32, description="控制事件名")
    text: str = Field(default="", max_length=4000, description="文字兜底提交内容")
    muted: bool = Field(default=False, description="静音开关状态")
    seq: int | None = Field(default=None, description="事件对应题号（播放完成/打断确认用）")
