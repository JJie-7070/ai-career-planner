# -*- coding: utf-8 -*-
"""长尾技能归一 Pydantic 模型（SubTask 11.4）。"""

from pydantic import BaseModel, Field


class LongTailJudgement(BaseModel):
    """LLM 对长尾技能等价性的判断结果。"""

    等价技能: str = Field(default="", description="归一到的词表技能名；无等价则为空字符串")
    理由: str = Field(default="", description="判断依据，需引用召回的 JD 片段")
