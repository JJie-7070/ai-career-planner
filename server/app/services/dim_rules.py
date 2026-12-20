# -*- coding: utf-8 -*-
"""五维强度规则引擎（M10-T1：判断型字段去 LLM 化）。

五维（创新/学习/抗压/沟通/实习）由确定性关键词规则从 JD 原文推导，替代学生模型
做判断——LLM 只干规则干不了的事（候选集内技能选择），判断型字段零漂移、可审计、
可回归测试。

输出结构（与教师画像字段对齐）：
- 等级：强（命中强关键词）/ 中（仅命中中档关键词）/ 岗位未明确说明（零命中）
- 依据：命中关键词 + 原文片段（±20 字），满足"画像必须附带原文依据"约定

关键词表按教师五维明确要求率校准（val 300 实测）：
创新 2.7% / 学习 29.7% / 抗压 17.3% / 沟通 48.7% / 实习 13.0%——
"开发/优化"这类高频泛词不入选，避免规则把全量 JD 判成"中"。
"""

import re

# 等级关键词：strong 命中 → 强；mid 命中 → 中
DIM_RULES: dict[str, dict[str, list[str]]] = {
    "创新能力": {
        "strong": ["创新", "创造", "独创", "开创新"],
        "mid": ["策划", "前沿技术", "合理化建议", "合理化建设", "改善提案", "新思路"],
    },
    "学习能力": {
        "strong": ["学习能力", "快速学习", "自学能力", "学习能力强", "持续学习", "善于学习"],
        "mid": ["培训体系", "钻研", "接受新事物", "求知欲", "乐于学习", "新技术", "传帮带"],
    },
    "抗压能力": {
        "strong": ["抗压", "吃苦耐劳", "高强度", "快节奏", "压力下", "承受压力"],
        "mid": ["加班", "倒班", "出差", "工作压力", "多任务", "期限"],
    },
    "沟通能力": {
        "strong": ["沟通能力", "表达能力", "善于沟通", "沟通协调", "语言表达"],
        "mid": ["沟通", "协作", "团队合作", "团队协作", "客户服务", "协调", "讲解", "应变能力", "跨部门"],
    },
    "实习能力": {
        "strong": ["实习经验", "实习经历", "实习生", "在校生", "在读"],
        "mid": ["实习", "无经验", "应届", "转正", "兼职", "校招", "零基础"],
    },
}

SNIPPET_RADIUS = 20
UNCLEAR = "岗位未明确说明"


def _snippet(text: str, keyword: str) -> str:
    """命中关键词的原文片段（±20 字），保证依据可回溯。"""
    idx = text.find(keyword)
    start = max(0, idx - SNIPPET_RADIUS)
    end = min(len(text), idx + len(keyword) + SNIPPET_RADIUS)
    return ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")


def infer_dim(jd_text: str, dim: str) -> dict:
    """单维度规则判定：{维度, 等级, 依据}。"""
    text = jd_text or ""
    for kw in DIM_RULES[dim]["strong"]:
        if kw in text:
            return {"维度": dim, "等级": "强", "依据": f"关键词「{kw}」：{_snippet(text, kw)}"}
    for kw in DIM_RULES[dim]["mid"]:
        if kw in text:
            return {"维度": dim, "等级": "中", "依据": f"关键词「{kw}」：{_snippet(text, kw)}"}
    return {"维度": dim, "等级": UNCLEAR, "依据": ""}


def infer_five_dims(jd_text: str) -> dict[str, dict]:
    """五维一次性判定，返回 {维度: 判定dict}。"""
    return {dim: infer_dim(jd_text, dim) for dim in DIM_RULES}
