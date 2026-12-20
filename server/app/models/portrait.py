# -*- coding: utf-8 -*-
"""岗位画像 Pydantic 模型（岗位画像 / 学生画像 / 匹配引擎共用，与命题 7 维度一致）。

字段命名与最小验证脚本（scripts/demo_min_verify.py）保持一致，保证评估口径统一。
"""

from pydantic import BaseModel, Field


class JobPortrait(BaseModel):
    """岗位画像结构。"""

    岗位名称: str
    专业技能: list[str] = Field(description="岗位要求的核心专业技能，每项格式为'技能名：要求说明'")
    证书要求: list[str]
    创新能力: str
    学习能力: str
    抗压能力: str
    沟通能力: str
    实习能力: str
    画像依据: list[str] = Field(description="每条画像结论对应的岗位描述原文摘录，保证可解释")
