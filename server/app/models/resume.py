# -*- coding: utf-8 -*-
"""简历优化 Skill 数据模型（阶段 C）。

结构化简历 → LLM 只输出基于原文的改写 diff（ResumeRewritePlan）→ 事实校验 →
模板渲染 docx。所有 LLM 输出用 Pydantic 校验，核心确定性解析/校验/渲染可单测。
"""

from pydantic import BaseModel, Field


class ResumeBlock(BaseModel):
    """经历类条目（教育/项目/实习/校园）：标题 + 时间/角色 + 要点。"""

    heading: str = Field(default="", description="条目名称（学校/项目名/公司岗位）")
    meta: str = Field(default="", description="时间、角色、专业等补充信息")
    bullets: list[str] = Field(default_factory=list, description="该条目的要点列表")


class ResumeContent(BaseModel):
    """确定性解析后的结构化简历（所有字段均来自原始简历文本）。"""

    name: str = ""
    contact: str = ""
    contact_lines: list[str] = Field(default_factory=list, description="联系方式按语义拆分的行")
    objective: str = ""
    education: list[ResumeBlock] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    projects: list[ResumeBlock] = Field(default_factory=list)
    internships: list[ResumeBlock] = Field(default_factory=list)
    certificates: list[str] = Field(default_factory=list)
    campus: list[ResumeBlock] = Field(default_factory=list)
    self_eval: str = ""
    other: list[str] = Field(default_factory=list)


class ResumeRewriteItem(BaseModel):
    """单条改写：只改写已有条目，必须带原文摘录作为事实依据。"""

    item_id: str = Field(description="被改写条目 id（来自可编辑条目列表，如 projects.0.bullets.1）")
    rewritten: str = Field(description="改写后的文本；只能重排/提炼/量化原文已有事实")
    source_quotes: list[str] = Field(
        default_factory=list,
        description="支撑改写的事实原文摘录（必须逐字来自原简历文本，至少一条）",
    )
    reason: str = Field(default="", description="为什么这样改（对应岗位要求的哪一点）")


class ResumeSuggestion(BaseModel):
    """建议补充项（待用户确认，不写入最终 docx 正文）。"""

    section: str = Field(default="", description="所属章节：项目经历/实习经历/专业技能/证书等")
    text: str = Field(description="建议补充的内容")
    reason: str = Field(default="", description="建议理由（对应岗位要求）")


class ResumeRewritePlan(BaseModel):
    """LLM 改写输出：改写条目 + 待确认建议。"""

    rewrites: list[ResumeRewriteItem] = Field(default_factory=list)
    suggestions: list[ResumeSuggestion] = Field(default_factory=list)


class ResumeOptimizeRequest(BaseModel):
    """简历优化请求（POST /api/resumes/optimize）。"""

    student_id: int
    job_code: str = Field(min_length=1)
    template_id: str = Field(default="tech")


class ResumeSuggestionApplyRequest(BaseModel):
    """采纳待确认建议并重新生成简历：text 为用户确认后的新内容/真实补充。"""

    student_id: int
    text: str = ""


class ResumeSuggestionApplyItem(BaseModel):
    """批量采纳中的单条建议：index 为建议序号，text 为用户确认后的真实内容。"""

    index: int = Field(ge=0)
    text: str = ""


class ResumeSuggestionsBatchApplyRequest(BaseModel):
    """批量采纳待确认建议并一次重新生成简历。"""

    student_id: int
    items: list[ResumeSuggestionApplyItem] = Field(min_length=1)
