# -*- coding: utf-8 -*-
"""画像文字补充服务：LLM 只抽取用户明确陈述的补充事实，后端确定性合并并归档旧画像。

口径：
- 不修改五维强度与竞争力，避免无依据抬分；完整度按确定性规则重算；
- 只追加/更正用户明确说出的信息，未识别到新内容时不写库、不产生历史版本；
- 旧画像归档到 profile_history（source=text_supplement），可追溯。
"""

import json

from server.app.core.db import db_conn, get_conn
from server.app.core.llm import chat_json
from server.app.models.student import ProfilePatch, StudentExtraction
from server.app.services.learning_plan import archive_profile
from server.app.services.students import compute_completeness

SUPPLEMENT_SYSTEM = (
    "你是画像补充抽取器。用户会用自然语言补充自己的真实经历、技能或信息。"
    "只抽取用户明确陈述的事实，不得推断、扩写或编造。"
    "输出 JSON，字段：姓名(str)、学历(str)、专业(str)、"
    "专业技能([str]，每项格式'技能名：掌握程度说明')、证书清单([str])、"
    "项目经历([str]，每项'项目名称：职责/成果')、实习经历([str]，每项'公司/岗位：内容')、"
    "画像依据([str]，从用户原话中摘录支撑补充的句子)。"
    "未提及的字段留空字符串或空数组；不要输出 JSON 以外的任何内容。"
)

FIELD_LABELS = {
    "姓名": "姓名",
    "学历": "学历",
    "专业": "专业",
    "专业技能": "专业技能",
    "证书清单": "证书清单",
    "项目经历": "项目经历",
    "实习经历": "实习经历",
    "画像依据": "画像依据",
}


def _skill_key(item: str) -> str:
    return str(item or "").split("：", 1)[0].split(":", 1)[0].strip().lower()


def _dedupe_key(field: str, item: str) -> str:
    if field == "专业技能":
        return _skill_key(item)
    return str(item or "").strip().lower()


def _load_student(student_id: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, profile_json, completeness, competitiveness, user_id"
            " FROM students WHERE id = ?",
            (int(student_id),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def supplement_profile_from_text(student_id: int, text: str) -> dict:
    """抽取并合并文字补充信息；返回变更摘要（updated=False 表示无新增事实）。"""
    row = _load_student(student_id)
    if row is None:
        raise ValueError(f"学生画像不存在：{student_id}")
    try:
        profile = json.loads(row["profile_json"] or "{}")
    except (ValueError, TypeError):
        profile = {}

    prompt = (
        "## 现有画像（仅用于避免重复，不要复述）\n"
        + json.dumps(
            {
                k: profile.get(k)
                for k in ("姓名", "学历", "专业", "专业技能", "证书清单", "项目经历", "实习经历")
                if profile.get(k)
            },
            ensure_ascii=False,
        )[:2500]
        + "\n\n## 用户本次补充\n"
        + str(text or "").strip()[:1500]
        + "\n\n请只输出 JSON。"
    )
    patch, _meta = chat_json(
        prompt, ProfilePatch, system=SUPPLEMENT_SYSTEM, temperature=0, cache=False
    )

    merged = dict(profile)
    added: dict[str, list[str]] = {}
    updated_scalars: dict[str, str] = {}
    for field in ("姓名", "学历", "专业"):
        val = str(getattr(patch, field) or "").strip()
        if val and val != str(merged.get(field) or "").strip():
            merged[field] = val
            updated_scalars[field] = val

    for field in ("专业技能", "证书清单", "项目经历", "实习经历", "画像依据"):
        incoming = [str(x).strip() for x in (getattr(patch, field) or []) if str(x).strip()]
        if not incoming:
            continue
        existing = list(merged.get(field) or [])
        seen = {_dedupe_key(field, x) for x in existing}
        additions = []
        for item in incoming:
            key = _dedupe_key(field, item)
            if not key or key in seen:
                continue
            seen.add(key)
            existing.append(item)
            additions.append(item)
        if additions:
            merged[field] = existing
            added[field] = additions

    if not updated_scalars and not added:
        return {
            "updated": False,
            "student_id": int(student_id),
            "提示": "没有识别到新的可补充内容，画像保持不变",
            "新增": {},
        }

    completeness = row["completeness"]
    try:
        completeness = compute_completeness(StudentExtraction.model_validate(merged))
    except Exception:  # noqa: BLE001 老画像结构不完整时保留原完整度
        pass

    archive_profile(
        student_id,
        row["profile_json"],
        row["completeness"],
        row["competitiveness"],
        source="text_supplement",
    )
    with db_conn() as conn:
        conn.execute(
            "UPDATE students SET profile_json = ?, completeness = ?, name = ? WHERE id = ?",
            (
                json.dumps(merged, ensure_ascii=False),
                completeness,
                str(merged.get("姓名") or row["name"] or ""),
                int(student_id),
            ),
        )
    return {
        "updated": True,
        "student_id": int(student_id),
        "提示": "画像已补充更新",
        "新增": added,
        "更新字段": updated_scalars,
        "完整度": round(float(completeness or 0), 1),
        "竞争力": row["competitiveness"],
        "详情路由": f"/student?student_id={student_id}",
    }
