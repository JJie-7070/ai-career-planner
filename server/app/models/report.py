# -*- coding: utf-8 -*-
"""生涯报告 Pydantic 模型（SubTask 6.1 / 6.2）。

报告 = 确定性章节（匹配分析/图谱路径，代码组装）+ LLM 叙述章节
（学生概况/维度解读/路径说明/行动计划/评估指标，结构化校验）。
"""

from pydantic import BaseModel, Field


class DimensionNote(BaseModel):
    """单维度解读（LLM 生成，可编辑）。"""

    维度: str
    解读: str


class SkillMatchSummary(BaseModel):
    """技能匹配摘要（确定性提取）。"""

    命中技能: list[str]
    缺失技能: list[str]
    长尾归一: list[str] = Field(description="每条'术语 → 归一结果（方式，相似度）'或'术语：未归一'")


class MatchAnalysis(BaseModel):
    """匹配分析章节：总分/得分确定性，优势短板规则组装，维度解读 LLM 生成。"""

    总分: float
    匹配等级: str
    权重: dict[str, float]
    维度得分: dict[str, float]
    优势: list[str]
    短板: list[str]
    维度解读: list[DimensionNote]
    技能匹配: SkillMatchSummary
    岗位画像已校准: bool = False


class PathStep(BaseModel):
    """图谱路径单步（graph_edges 确定性查询）。"""

    边类型: str = Field(description="晋升 / 换岗")
    目标岗位: str
    说明: str = ""


class CareerGoal(BaseModel):
    """职业目标与路径章节。"""

    目标岗位: str
    发展路径: list[PathStep] = Field(default_factory=list, description="图谱中无路径数据时为空")
    路径说明: str


class PlanAction(BaseModel):
    """行动计划条目。"""

    事项: str
    依据: str = Field(default="", description="来源：匹配短板 / 岗位画像 / 相似岗位案例 / 引用资料")


class PlanStage(BaseModel):
    """一个行动阶段（短期 / 中期）。"""

    阶段: str
    周期: str = ""
    行动项: list[PlanAction]


class EvaluationPlan(BaseModel):
    """评估与调整章节。"""

    评估周期: str = ""
    指标: list[str]


class ResourceItem(BaseModel):
    """成长资源包单条推荐（确定性候选 + LLM 理由回填）。"""

    文档: str = Field(description="KB 文档前缀号（如 '03'）")
    文档名: str = Field(default="", description="展示名（去序号去扩展名），由 kb_chunks 实际文件解析")
    方向: str = Field(default="", description="后端开发 / 前端开发 / 算法与数据 / 测试与运维 / 通用")
    锚定短板: list[str] = Field(default_factory=list, description="触发该文档的缺失技能/短板")
    摘录: str = Field(default="", description="该文档聚合相似度 top-1 片段（截断）")
    相似度: float = 0.0
    推荐理由: str = Field(default="", description="LLM 回填，锚定学生短板；缺省用默认理由")


class GrowthResourcePack(BaseModel):
    """成长资源包章节（一期A）。"""

    候选数: int = Field(default=0, description="去重前候选总数，completeness 判断依据（0=KB 未嵌入等常态）")
    推荐: list[ResourceItem] = Field(default_factory=list)
    过滤留痕: list[str] = Field(default_factory=list, description="LLM 菜单外文档剔除等审计记录")


class ResourceReason(BaseModel):
    """LLM 生成的资源推荐理由（文档名必须来自候选菜单，代码侧校验回填）。"""

    文档: str
    推荐理由: str


class CareerReport(BaseModel):
    """完整生涯报告结构。"""

    标题: str
    学生概况: str
    匹配分析: MatchAnalysis
    职业目标与路径: CareerGoal
    行动计划: list[PlanStage]
    评估与调整: EvaluationPlan
    成长资源包: GrowthResourcePack = Field(default_factory=GrowthResourcePack)


# ---------- LLM 生成 / 润色的中间模型 ----------


class ReportDraft(BaseModel):
    """LLM 生成的报告叙述部分。"""

    学生概况: str
    维度解读: list[DimensionNote]
    路径说明: str
    行动计划: list[PlanStage]
    评估与调整: EvaluationPlan
    资源包理由: list[ResourceReason] = Field(
        default_factory=list,
        description="文档名必须来自候选菜单，菜单外由代码侧剔除留痕",
    )


class PolishText(BaseModel):
    """文本润色输出。"""

    润色文本: str


class PolishPlan(BaseModel):
    """行动计划润色输出（结构不变，仅优化表述）。"""

    行动计划: list[PlanStage]


class PolishNotes(BaseModel):
    """维度解读润色输出。"""

    维度解读: list[DimensionNote]
