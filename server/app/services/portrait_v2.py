# -*- coding: utf-8 -*-
"""选择式画像 v2（M10-T1）：学生只选不造，幻觉结构性归零。

与教师画像（JobPortrait，自由生成）的关系：
- 任务定义一致（JD → 画像），但学生输出约束更严：技能名必须逐字来自候选池
  （candidates.extract_candidates 产出），证据链由规则从 JD 原文自动摘录；
- 结构性保证由 enforce_selection 强制执行——候选池之外的名字一律剔除并记录，
  不依赖"祈祷模型听话"。

组件：
- SkillSelection：学生选择输出 schema（LLM 返回，Pydantic 校验）；
- PortraitV2：完整画像 schema（技能来自候选池、五维来自规则引擎、依据来自原文摘录）；
- enforce_selection：把 SkillSelection + JD 组装成 PortraitV2，执行结构性校验。
"""

import re

from pydantic import BaseModel, Field

from server.app.rag.candidates import norm_key  # noqa: F401 供外部复用
from server.app.rag.candidates import extract_candidates, split_jd_prompt
from server.app.services.dim_rules import infer_five_dims

UNCLEAR = "岗位未明确说明"

# 学生选择任务的 system prompt（T2 构造训练数据与推理共用，保持逐字一致）
SELECT_SYSTEM = (
    "你是岗位分析专家。用户会提供岗位 JD 和从 JD 原文提取的候选技能列表。"
    "请从候选列表中选出该岗位真正要求的专业技能，并给出要求说明。"
    "必须严格输出 JSON：专业技能(字符串数组，每项格式为'候选技能名：要求说明'，"
    "候选技能名必须逐字来自候选列表，不得改写、不得组合、不得输出候选之外的任何技能)、"
    "证书要求(字符串数组，仅当 JD 明确提到证书/资格时填写，无则为空数组)。"
    "不要输出 JSON 以外的任何内容。"
)

SELECT_USER_TEMPLATE = "岗位名称：{title}\n\n岗位描述：{desc}\n\n候选技能列表：{candidates}"


class SkillSelection(BaseModel):
    """学生选择输出：技能名部分由校验层强制来自候选池。"""

    专业技能: list[str] = Field(default_factory=list, description="每项格式'候选技能名：要求说明'")
    证书要求: list[str] = Field(default_factory=list)


class PortraitV2(BaseModel):
    """完整画像 v2：技能=候选池选择，五维=规则引擎，依据=原文摘录。"""

    岗位名称: str
    专业技能: list[str] = Field(default_factory=list)
    证书要求: list[str] = Field(default_factory=list)
    创新能力: str = UNCLEAR
    学习能力: str = UNCLEAR
    抗压能力: str = UNCLEAR
    沟通能力: str = UNCLEAR
    实习能力: str = UNCLEAR
    画像依据: list[str] = Field(default_factory=list)


def _jd_sentence(text: str, keyword: str, radius: int = 30) -> str:
    """摘录候选名在 JD 中的原文片段作为画像依据；找不到返回空。"""
    idx = text.find(keyword)
    if idx < 0:  # 候选名带大小写/空格差异时按规范化原文回退查找
        for m in re.finditer(re.escape(keyword), text, re.I):
            idx = m.start()
            break
    if idx < 0:
        return ""
    start = max(0, idx - radius)
    end = min(len(text), idx + len(keyword) + radius)
    return ("…" if start > 0 else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def enforce_selection(
    jd_text: str, title: str, selection: SkillSelection
) -> tuple[PortraitV2, dict]:
    """组装 PortraitV2 并执行结构性幻觉校验。

    返回 (画像, 审计日志)。审计日志记录被剔除的候选外技能/证书——
    学生如果试图输出候选池之外的名字，这里会拦下并留痕。
    jd_text 允许传模板化 prompt（含"岗位描述："标记），候选挖掘只作用于描述正文。
    """
    _, desc = split_jd_prompt(jd_text)
    desc = desc or jd_text
    cands = extract_candidates(desc)
    pool_map = {norm_key(c): c for c in cands["lexicon"] + cands["spans"] if norm_key(c)}
    cert_pool = {norm_key(c) for c in cands["certs"] + cands["spans"] + cands["lexicon"] if norm_key(c)}

    skills: list[str] = []
    dropped_skills: list[str] = []
    evidences: list[str] = []
    for item in selection.专业技能:
        name = item.split("：")[0].split(":")[0].strip()
        canonical = pool_map.get(norm_key(name))
        if canonical is None:
            dropped_skills.append(item[:60])
            continue
        if canonical not in skills:
            skills.append(f"{canonical}：{item.split('：', 1)[1].strip() if '：' in item or ':' in item else '岗位要求'}")
            snippet = _jd_sentence(desc, canonical)
            if snippet:
                evidences.append(f"{canonical} ← {snippet}")

    certs: list[str] = []
    dropped_certs: list[str] = []
    for cert in selection.证书要求:
        name = cert.strip()
        if name and norm_key(name) in cert_pool:
            certs.append(name)
        elif name:
            dropped_certs.append(name[:60])

    dims = infer_five_dims(desc)
    portrait = PortraitV2(
        岗位名称=title.strip() or UNCLEAR,
        专业技能=skills,
        证书要求=certs,
        创新能力=dims["创新能力"]["等级"],
        学习能力=dims["学习能力"]["等级"],
        抗压能力=dims["抗压能力"]["等级"],
        沟通能力=dims["沟通能力"]["等级"],
        实习能力=dims["实习能力"]["等级"],
        画像依据=evidences,
    )
    audit = {
        "候选池大小": len(pool_map),
        "保留技能数": len(skills),
        "剔除技能数": len(dropped_skills),
        "剔除技能": dropped_skills,
        "剔除证书": dropped_certs,
    }
    return portrait, audit
