# -*- coding: utf-8 -*-
"""学生画像 Pydantic 模型（SubTask 4.2）。

字段命名与评估集标注真值（data/evaluation/students/*.json）对齐，
保证 Task 8.2 画像关键信息准确率可直接做字段级比对。
"""

from pydantic import BaseModel, Field

DIM_NAMES = ("创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力")
DIM_LEVELS = ("强", "中", "弱", "简历未体现")


class StudentExtraction(BaseModel):
    """LLM 从简历文本抽取的学生画像。"""

    姓名: str = Field(default="", description="简历中的姓名；未提及则为空")
    学历: str = Field(default="", description="学历：博士/硕士/本科/专科等；未提及写'简历未体现'")
    专业: str = Field(default="", description="专业名称；未提及写'简历未体现'")
    专业技能: list[str] = Field(default_factory=list, description="每项格式'技能名：掌握程度说明'")
    证书清单: list[str] = Field(default_factory=list)
    项目经历: list[str] = Field(default_factory=list, description="每项'项目名称：一句话职责/成果'")
    实习经历: list[str] = Field(default_factory=list, description="每项'公司/岗位：一句话内容'")
    维度强度: dict[str, str] = Field(
        default_factory=dict,
        description=f"五维强度，键为 {DIM_NAMES}，值取 {DIM_LEVELS} 之一；简历无依据的维度如实写'简历未体现'",
    )
    维度依据: dict[str, str] = Field(
        default_factory=dict, description="每维强度的原文依据；无依据维度值为空字符串"
    )
    竞争力评分: int = Field(ge=0, le=100, description="综合竞争力 0-100")
    竞争力理由: str = Field(default="", description="评分依据：技能深度、项目/实习含金量、证书、表达质量")
    画像依据: list[str] = Field(default_factory=list, description="关键画像结论对应的简历原文摘录")


class StudentFormInput(BaseModel):
    """表单录入通道的输入（与简历解析结果走同一画像服务）。"""

    姓名: str = ""
    学历: str = ""
    专业: str = ""
    专业技能: list[str] = Field(default_factory=list)
    证书清单: list[str] = Field(default_factory=list)
    项目经历: list[str] = Field(default_factory=list)
    实习经历: list[str] = Field(default_factory=list)
    校园经历: str = ""
    自我评价: str = ""


class ProfilePatch(BaseModel):
    """用户用文字补充画像时，LLM 仅抽取用户明确陈述的补充事实。"""

    姓名: str = Field(default="", description="用户明确补充/更正的姓名；未提及留空")
    学历: str = Field(default="", description="用户明确补充/更正的学历；未提及留空")
    专业: str = Field(default="", description="用户明确补充/更正的专业；未提及留空")
    专业技能: list[str] = Field(default_factory=list, description="新增技能，每项格式'技能名：掌握程度说明'")
    证书清单: list[str] = Field(default_factory=list, description="新增证书")
    项目经历: list[str] = Field(default_factory=list, description="新增项目经历，每项'项目名称：职责/成果'")
    实习经历: list[str] = Field(default_factory=list, description="新增实习经历，每项'公司/岗位：内容'")
    画像依据: list[str] = Field(default_factory=list, description="用户原话中支撑上述补充的摘录")
