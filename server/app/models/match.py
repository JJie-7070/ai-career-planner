# -*- coding: utf-8 -*-
"""人岗匹配 API 模型（SubTask 5.3）。"""

from pydantic import BaseModel, Field


class MatchRequest(BaseModel):
    """匹配请求：student_id + 岗位编码 + 可选自定义权重。"""

    student_id: int = Field(description="students 表 id")
    job_code: str = Field(description="职位编码")
    weights: dict[str, float] | None = Field(
        default=None,
        description="四维权重 {基础要求,职业技能,职业素养,发展潜力}，留空用默认 0.2/0.4/0.2/0.2；自动归一化",
    )


class MatchCompareRequest(BaseModel):
    """多岗位对比请求（一期B）：2-5 个岗位共享同一套权重做控制变量对比。"""

    student_id: int = Field(description="students 表 id")
    job_codes: list[str] = Field(
        min_length=2, max_length=5, description="2-5 个职位编码；单岗位请走 POST /api/match"
    )
    weights: dict[str, float] | None = Field(
        default=None,
        description="四维权重（对比内共享一套），留空用默认 0.2/0.4/0.2/0.2；自动归一化",
    )
