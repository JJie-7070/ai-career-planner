# -*- coding: utf-8 -*-
"""行动闭环建议模型（扩展迭代三期）：简历优化建议 / 面试准备包。"""

from pydantic import BaseModel, Field


# ---------- 3.1 简历优化建议 ----------


class GapItem(BaseModel):
    """确定性差距项（规则组装，可单测）。"""

    类型: str = Field(description="缺失技能 / 项目经历 / 证书 / 实习")
    内容: str
    依据: str = Field(default="", description="来源说明（岗位要求 vs 学生现状）")


class ResumeSuggestion(BaseModel):
    """单条改写建议（LLM 生成，锚定差距项）。"""

    对象条目: str = Field(description="针对的差距项或简历条目")
    改写建议: str
    要点: list[str] = Field(default_factory=list, description="改写时必须覆盖的关键词/数据")


class ResumeAdvice(BaseModel):
    """简历优化建议输出。"""

    总评: str
    改写建议: list[ResumeSuggestion]
    引用资料: list[str] = Field(default_factory=list, description="KB 08 方法论检索来源")


# ---------- 3.2 面试准备包 ----------


class InterviewQuestion(BaseModel):
    """单道面试题（演练模式的数据底座）。"""

    问题: str
    考察点: str = ""
    参考要点: list[str] = Field(default_factory=list, description="好答案要点清单，演练对照评分用")
    追问链: list[str] = Field(default_factory=list, description="面试官可能的 1-2 层追问")


class InterviewGroup(BaseModel):
    """按技能分组的面试题组。"""

    技能: str = Field(description="必须来自命中∪缺失技能集，候选外由代码侧剔除")
    类别: str = Field(default="已掌握", description="已掌握 / 缺失")
    问题: list[InterviewQuestion] = Field(default_factory=list)
    应对策略: str = Field(default="", description="缺失技能的诚实应对话术")


class InterviewPrepDraft(BaseModel):
    """LLM 生成的面试准备包草稿（技能分组受候选集约束）。"""

    自我介绍: str
    自我介绍精简: str = Field(default="", description="30 秒版，速览卡用")
    分组: list[InterviewGroup]
    反问面试官: list[str] = Field(default_factory=list)


class InterviewPrep(BaseModel):
    """面试准备包最终结构（过滤 + 确定性评分后）。"""

    自我介绍: str
    自我介绍精简: str = ""
    分组: list[InterviewGroup]
    反问面试官: list[str] = Field(default_factory=list)
    准备度: float = Field(description="命中技能/必需技能 × 100，确定性计算")
    菜单口径: str = Field(default="", description="技能菜单来源说明；降级（JD 原文口径）时非空")
    过滤留痕: list[str] = Field(default_factory=list)
    引用资料: list[str] = Field(default_factory=list, description="KB 09 检索来源")


class AnswerFeedback(BaseModel):
    """演练单题反馈（LLM 对照参考要点生成）。"""

    覆盖要点: list[str] = Field(default_factory=list)
    遗漏要点: list[str] = Field(default_factory=list)
    改进建议: str
