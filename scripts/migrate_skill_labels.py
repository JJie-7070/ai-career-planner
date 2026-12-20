# -*- coding: utf-8 -*-
"""清理历史画像同步数据：短技能标签 + 合并/截断成长计划验收依据（可重复执行）。

背景：早期成长计划同步把任务全称写进技能条目并逐技能重复写入画像依据。
现行写入已改为短标签「HTML：计划确认掌握」，并把同一任务的验收依据合并为一条、
截断过长任务标题。本脚本同步清理当前学生画像中的历史长文本。

用法：python scripts/migrate_skill_labels.py [--dry-run]
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.app.core.db import get_conn  # noqa: E402

LONG_RE = re.compile(r"^([^：:]+)[：:]计划确认掌握（任务《(.+)》验收完成）$")
TASK_EVIDENCE_RE = re.compile(r"^成长计划任务《(.+?)》验收完成，确认掌握技能：(.+)$")


def shorten(skill: str) -> tuple[str, str | None]:
    m = LONG_RE.match(skill.strip())
    if not m:
        return skill, None
    name, task = m.group(1).strip(), m.group(2).strip()
    return f"{name}：计划确认掌握", task


def compact_evidence(evidence: list[str]) -> list[str]:
    """把同一任务的逐技能依据合并为一条，并截断过长任务标题。"""
    kept: list[str] = []
    tasks: dict[str, list[str]] = {}
    order: list[str] = []
    for line in evidence:
        m = TASK_EVIDENCE_RE.match(str(line).strip())
        if not m:
            kept.append(str(line))
            continue
        task, skills_text = m.group(1).strip(), m.group(2).strip()
        if task not in tasks:
            tasks[task] = []
            order.append(task)
        for sk in re.split(r"[、,，]", skills_text):
            sk = sk.strip()
            if sk and sk not in tasks[task]:
                tasks[task].append(sk)
    for task in order:
        short_task = task if len(task) <= 28 else task[:28] + "…"
        kept.append(f"成长计划任务《{short_task}》验收完成，确认掌握技能：{'、'.join(tasks[task])}")
    return kept


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, profile_json FROM students").fetchall()
        changed_students, changed_skills = 0, 0
        for row in rows:
            profile = json.loads(row["profile_json"] or "{}")
            skills = profile.get("专业技能") or []
            evidence = list(profile.get("画像依据") or [])
            new_skills, changed = [], False
            for skill in skills:
                short, task = shorten(str(skill))
                if task:
                    changed = True
                    changed_skills += 1
                new_skills.append(short)
            new_evidence = compact_evidence(evidence)
            if new_evidence != evidence:
                changed = True
            if changed:
                changed_students += 1
                profile["专业技能"] = new_skills
                profile["画像依据"] = new_evidence
                if not dry_run:
                    conn.execute(
                        "UPDATE students SET profile_json = ? WHERE id = ?",
                        (json.dumps(profile, ensure_ascii=False), row["id"]),
                    )
        if not dry_run:
            conn.commit()
        print(f"{'[dry-run] ' if dry_run else ''}已处理学生 {changed_students} 名，收敛技能标签 {changed_skills} 条")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
