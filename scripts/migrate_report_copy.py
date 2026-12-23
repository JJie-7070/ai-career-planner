# -*- coding: utf-8 -*-
"""修正历史生涯报告中的旧术语与技能命中摘要（可重复执行，不调用 LLM）。

处理范围（reports.content_json）：
1. 全量替换「四维」→「四方面」，与前端文案口径一致。
2. 职业技能优势行「已掌握岗位要求技能 x/y 项」按最近一次匹配的 requirement_groups
   重新计算（任一满足组只算 1 项），与匹配结果页展示保持一致。

用法：
    python scripts/migrate_report_copy.py --dry-run  # 仅统计不写库
    python scripts/migrate_report_copy.py            # 执行迁移
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.app.core.db import get_conn  # noqa: E402

SKILL_LINE_RE = re.compile(r"^职业技能（[^）]*）：已掌握岗位要求技能")


def _skill_hit_summary(skill: dict) -> str | None:
    groups = skill.get("requirement_groups") or []
    if groups:
        matched = set(skill.get("matched_skills") or [])
        hit = sum(1 for g in groups if any(name in matched for name in (g.get("技能") or [])))
        suffix = "（含任一满足组）" if any(g.get("类型") == "任一" for g in groups) else ""
        return f"已掌握岗位要求技能 {hit}/{len(groups)} 项{suffix}"
    required = skill.get("required_skills") or []
    if not required:
        return None
    return f"已掌握岗位要求技能 {len(skill.get('matched_skills') or [])}/{len(required)} 项"


def _replace_term(obj):
    if isinstance(obj, str):
        return obj.replace("四维", "四方面")
    if isinstance(obj, list):
        return [_replace_term(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _replace_term(v) for k, v in obj.items()}
    return obj


def _latest_skill_summary(conn, student_id: int, job_code: str) -> str | None:
    row = conn.execute(
        "SELECT result_json FROM match_results WHERE student_id = ? AND job_code = ? "
        "ORDER BY CASE source WHEN 'matrix' THEN 1 ELSE 0 END, id DESC LIMIT 1",
        (student_id, job_code),
    ).fetchone()
    if not row or not row["result_json"]:
        return None
    try:
        data = json.loads(row["result_json"])
    except json.JSONDecodeError:
        return None
    skill = data.get("技能匹配") or {}
    return _skill_hit_summary(skill)


def main() -> None:
    parser = argparse.ArgumentParser(description="修正历史生涯报告文案")
    parser.add_argument("--dry-run", action="store_true", help="仅统计不写库")
    args = parser.parse_args()

    conn = get_conn()
    conn.row_factory = lambda cursor, row: {
        desc[0]: row[i] for i, desc in enumerate(cursor.description)
    }
    changed_reports = 0
    replaced_term = 0
    replaced_skill_line = 0
    try:
        rows = conn.execute("SELECT id, student_id, job_code, content_json FROM reports").fetchall()
        for row in rows:
            try:
                content = json.loads(row["content_json"])
            except json.JSONDecodeError:
                continue
            before = json.dumps(content, ensure_ascii=False)
            updated = _replace_term(content)

            summary = _latest_skill_summary(conn, row["student_id"], row["job_code"])
            analysis = updated.get("匹配分析") if isinstance(updated, dict) else None
            strengths = analysis.get("优势") if isinstance(analysis, dict) else None
            if summary and isinstance(strengths, list):
                for i, line in enumerate(strengths):
                    if isinstance(line, str) and SKILL_LINE_RE.match(line):
                        prefix = line.split("：", 1)[0]
                        new_line = f"{prefix}：{summary}"
                        if new_line != line:
                            strengths[i] = new_line
                            replaced_skill_line += 1

            after = json.dumps(updated, ensure_ascii=False)
            if after == before:
                continue
            changed_reports += 1
            if "四维" in before:
                replaced_term += 1
            if not args.dry_run:
                conn.execute(
                    "UPDATE reports SET content_json = ? WHERE id = ?",
                    (after, row["id"]),
                )
                try:
                    vrows = conn.execute(
                        "SELECT id, content_json FROM report_versions WHERE report_id = ?",
                        (row["id"],),
                    ).fetchall()
                except Exception:  # noqa: BLE001 老库无版本表时跳过
                    vrows = []
                for vrow in vrows:
                    try:
                        vcontent = json.loads(vrow["content_json"])
                    except (json.JSONDecodeError, TypeError):
                        continue
                    vupdated = _replace_term(vcontent)
                    vafter = json.dumps(vupdated, ensure_ascii=False)
                    if vafter != (vrow["content_json"] or ""):
                        conn.execute(
                            "UPDATE report_versions SET content_json = ? WHERE id = ?",
                            (vafter, vrow["id"]),
                        )
        if not args.dry_run:
            conn.commit()
    finally:
        conn.close()

    mode = "仅统计" if args.dry_run else "已写库"
    print(
        f"[{mode}] 待处理报告 {changed_reports} 份，含「四维」{replaced_term} 份，"
        f"修正技能命中行 {replaced_skill_line} 处"
    )


if __name__ == "__main__":
    main()
