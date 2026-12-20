# -*- coding: utf-8 -*-
"""Agent 请求与工具参数模型（前端形态改造批次 2）。

工具参数模型既生成 JSON Schema 给 LLM，又在执行前做二次校验（双向设防）。
"""

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """对话请求：session_id 为空则新建会话。"""

    session_id: int | None = None
    student_id: int | None = None
    message: str = Field(min_length=1, max_length=2000)


class ConfirmRequest(BaseModel):
    """确认请求：恢复 awaiting_confirm 状态的会话；student_id 用于会话归属校验。"""

    session_id: int
    approved: bool = True
    note: str = ""
    student_id: int | None = None


class SessionRenameRequest(BaseModel):
    """会话自定义标题：title 为空表示恢复默认（首条用户消息）。"""

    student_id: int
    title: str = Field(default="", max_length=80)


# ---------- 工具参数模型 ----------


class StudentRef(BaseModel):
    """学生引用：不确定时留空，由编排器注入当前学生。"""

    student_id: int | None = Field(default=None, description="学生 id；不确定时留空，默认使用当前学生")


class MatchRunArgs(StudentRef):
    """发起人岗匹配。"""

    job_code: str = Field(default="", description="职位编码；已知时优先")
    job_keyword: str = Field(default="", description="岗位名关键词（如 '前端'）；job_code 为空时用关键词搜索")


class ReportCreateArgs(StudentRef):
    """生成生涯报告（写操作，需用户确认）。"""

    job_code: str = Field(default="", description="职位编码；已知时优先")
    job_keyword: str = Field(default="", description="岗位名关键词；job_code 为空时用关键词搜索")


class NavigateArgs(BaseModel):
    """页面跳转（可带站内查询参数）。"""

    route: str = Field(
        description="目标路由：/match /reports /explore /prep /plan /interview /student /workbench 等站内路由之一"
    )
    params: dict[str, str | int] = Field(
        default_factory=dict,
        description="可选查询参数，仅支持 student_id / job_code / match_id / report_id（如跳某条匹配的证据链或指定报告）",
    )


class MatchDetailArgs(StudentRef):
    """查询单条匹配的完整证据链（含四维得分与技能命中缺失）。"""

    match_id: int = Field(description="匹配记录 id（来自 run_match 结果或匹配历史）")


class FollowupItem(BaseModel):
    """回复尾部的快捷操作项：fill=预填话术，route=站内跳转。"""

    label: str = Field(min_length=1, max_length=12)
    type: str = Field(pattern="^(fill|route)$")
    value: str = Field(min_length=1, max_length=300)


class FollowupsBlock(BaseModel):
    """最终回复末尾的后续操作块（LLM 可省略；解析失败静默降级为无 chips）。"""

    followups: list[FollowupItem] = Field(default_factory=list, max_length=3)


class TaskRef(BaseModel):
    """学习任务引用（task_id 由 get_plan_tasks 查询获得）。"""

    task_id: int = Field(description="学习任务 id")


class ResumeOptimizeArgs(StudentRef):
    """简历优化 Skill（写操作，需确认；异步任务产出 docx）。"""

    job_code: str = Field(default="", description="目标岗位编码；已知时优先")
    job_keyword: str = Field(default="", description="岗位名关键词；job_code 为空时用关键词搜索")
    template_id: str = Field(default="tech", description="简历模板：tech（技术研发）/ campus（校招通用）/ data（数据算法）")


class MockInterviewArgs(StudentRef):
    """启动模拟面试（写操作，需确认；创建面试会话并跳转 workspace）。"""

    job_code: str = Field(default="", description="目标岗位编码；已知时优先")
    job_keyword: str = Field(default="", description="岗位名关键词；job_code 为空时用关键词搜索")
    mode: str = Field(default="technical", description="面试类型：technical（技术面）/ general（综合面）")
    report_id: int | None = Field(default=None, description="报告 id（从报告页启动时可带，作为目标岗位上下文）")


class InterviewSummaryArgs(StudentRef):
    """查询最近一次模拟面试评估摘要。"""
