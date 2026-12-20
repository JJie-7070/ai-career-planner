# -*- coding: utf-8 -*-
"""学生画像服务（SubTask 4.2）。

- LLM 结构化抽取（对齐评估集字段）+ LLM 竞争力评分
- 完整度评分为确定性规则（字段覆盖率加权），可回归测试
- 简历通道与表单通道走同一抽取服务
"""

from server.app.core.llm import chat_json
from server.app.models.student import DIM_NAMES, StudentExtraction, StudentFormInput

EXTRACTION_SYSTEM = (
    "你是简历分析专家。从用户提供的简历文本中抽取结构化学生画像，必须严格输出 JSON，字段为："
    "姓名(字符串)、学历(字符串：博士/硕士/本科/专科等，未提及写'简历未体现')、"
    "专业(字符串，未提及写'简历未体现')、"
    "专业技能(字符串数组，每项格式'技能名：掌握程度说明')、"
    "证书清单(字符串数组)、项目经历(字符串数组，每项'项目名称：一句话职责/成果')、"
    "实习经历(字符串数组，每项'公司/岗位：一句话内容')、"
    "维度强度(对象，键固定为：创新能力、学习能力、抗压能力、沟通能力、实习能力；"
    "值只能取：强/中/弱/简历未体现。逐维独立判定，锚点如下："
    "实习能力：有实习/兼职经历评'强'；没有实习经历评'弱'。"
    "学习能力：技能条目中'熟练掌握/系统学习…有实践经历'类表述≥3条评'强'；"
    "仅'熟悉/能独立完成/掌握/会使用'类表述评'中'；仅'了解/初步认识/接触过'类表述评'弱'。"
    "沟通能力：担任组织角色并多次组织活动评'强'；有协作/协助组织/参与集体事务表述评'中'；"
    "无任何相关表述评'弱'。"
    "抗压能力：描述并行多任务且按期交付评'强'；自评提到能承受压力、适应快节奏评'中'；"
    "无相关内容评'弱'。"
    "创新能力：主导技术方案优化并量化效果评'强'；项目描述具体完整（技术选型+实现细节或量化数据）评'中'；"
    "仅简单作业或无项目评'弱'。"
    "'简历未体现'仅用于简历内容残缺到无法判断的场合。)、"
    "维度依据(对象，同样的键，值为对应简历原文摘录，无依据则为空字符串)、"
    "竞争力评分(0-100 整数)、竞争力理由(字符串)、"
    "画像依据(字符串数组，关键画像结论对应的简历原文摘录)。"
    "不要输出 JSON 以外的任何内容。"
)

COMPLETENESS_WEIGHTS = {
    "基本信息": 0.20,   # 姓名+学历+专业齐全
    "专业技能": 0.25,
    "证书清单": 0.10,
    "项目经历": 0.15,
    "实习经历": 0.15,
    "五维维度": 0.15,   # 五个维度均分，每个 0.03
}


def compute_completeness(profile: StudentExtraction) -> float:
    """确定性完整度评分（0-100）：字段覆盖率加权，可回归测试。"""
    score = 0.0
    if profile.姓名 and profile.学历 not in ("", "简历未体现") and profile.专业 not in ("", "简历未体现"):
        score += COMPLETENESS_WEIGHTS["基本信息"]
    if profile.专业技能:
        score += COMPLETENESS_WEIGHTS["专业技能"]
    if profile.证书清单:
        score += COMPLETENESS_WEIGHTS["证书清单"]
    if profile.项目经历:
        score += COMPLETENESS_WEIGHTS["项目经历"]
    if profile.实习经历:
        score += COMPLETENESS_WEIGHTS["实习经历"]
    covered = sum(
        1 for dim in DIM_NAMES if profile.维度强度.get(dim) not in (None, "", "简历未体现")
    )
    score += COMPLETENESS_WEIGHTS["五维维度"] * covered / len(DIM_NAMES)
    return round(score * 100, 1)


def _profile_text(profile: StudentExtraction) -> str:
    lines = [f"姓名：{profile.姓名 or '未提供'}", f"学历：{profile.学历 or '未提供'}",
             f"专业：{profile.专业 or '未提供'}"]
    if profile.专业技能:
        lines.append("专业技能：" + "；".join(profile.专业技能))
    if profile.证书清单:
        lines.append("证书清单：" + "、".join(profile.证书清单))
    if profile.项目经历:
        lines.append("项目经历：" + "；".join(profile.项目经历))
    if profile.实习经历:
        lines.append("实习经历：" + "；".join(profile.实习经历))
    if profile.维度依据:
        lines.append("维度依据：" + "；".join(f"{k}：{v}" for k, v in profile.维度依据.items() if v))
    return "\n".join(lines)


def extract_from_resume_text(resume_text: str) -> dict:
    """简历文本 → 画像抽取 + 完整度/竞争力评分，返回入库结构。"""
    prompt = f"简历文本：\n{resume_text[:6000]}"
    # temperature=0：抽取/分类任务一致性优先；幂等缓存避免重复上传同简历重复计费
    profile, meta = chat_json(prompt, StudentExtraction, system=EXTRACTION_SYSTEM, temperature=0, cache=True)
    result = _finalize(profile)
    result["llm_meta"] = meta  # 评估脚本统计延迟/成本用
    return result


def extract_from_form(form: StudentFormInput) -> dict:
    """表单录入 → 拼装为结构化文本后走同一抽取服务（保证两通道画像口径一致）。"""
    profile, meta = chat_json(
        _profile_text_from_form(form), StudentExtraction, system=EXTRACTION_SYSTEM, temperature=0, cache=True
    )
    result = _finalize(profile)
    result["llm_meta"] = meta  # 评估脚本统计延迟/成本用
    return result


def _profile_text_from_form(form: StudentFormInput) -> str:
    parts = [f"姓名：{form.姓名 or '未提供'}", f"学历：{form.学历 or '未提供'}", f"专业：{form.专业 or '未提供'}"]
    if form.专业技能:
        parts.append("专业技能：" + "；".join(form.专业技能))
    if form.证书清单:
        parts.append("证书清单：" + "、".join(form.证书清单))
    if form.项目经历:
        parts.append("项目经历：" + "；".join(form.项目经历))
    if form.实习经历:
        parts.append("实习经历：" + "；".join(form.实习经历))
    if form.校园经历:
        parts.append("校园经历：" + form.校园经历)
    if form.自我评价:
        parts.append("自我评价：" + form.自我评价)
    return "以下为学生在表单中逐项填写的内容，请据此抽取学生画像：\n" + "\n".join(parts)


def _finalize(profile: StudentExtraction) -> dict:
    completeness = compute_completeness(profile)
    return {
        "profile": profile.model_dump(),
        "completeness": completeness,
        "competitiveness": profile.竞争力评分,
        "competitiveness_reason": profile.竞争力理由,
    }


def save_student(conn, name: str, input_type: str, result: dict, user_id: int | None = None) -> int:
    """写入 students 表，返回 id；登录用户创建时绑定归属 user_id。"""
    if user_id is not None:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness, user_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                name, input_type, _to_json(result["profile"]), result["completeness"],
                result["competitiveness"], int(user_id),
            ),
        )
    else:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, input_type, _to_json(result["profile"]), result["completeness"], result["competitiveness"]),
        )
    conn.commit()
    return cur.lastrowid


def _to_json(profile: dict) -> str:
    import json

    return json.dumps(profile, ensure_ascii=False)
