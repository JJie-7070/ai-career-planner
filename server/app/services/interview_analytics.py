# -*- coding: utf-8 -*-
"""模拟面试跨场次分析（P2-2）：历史趋势、维度均分、薄弱技能频次（纯确定性，无 LLM）。"""

import json
from collections import Counter

from server.app.core.db import db_conn
from server.app.services.interview import (
    _difficulty_label,
    _mode_label,
    ensure_interview_tables,
)


def student_interview_trends(student_id: int, job_code: str | None = None) -> dict:
    """该学生已完成评估的模拟面试跨场次汇总，可按岗位过滤。"""
    with db_conn() as conn:
        ensure_interview_tables(conn)
        sql = (
            "SELECT id, job_code, mode, difficulty, overall_json, created_at"
            " FROM interview_sessions"
            " WHERE student_id = ? AND status = 'finished' AND overall_json != ''"
        )
        params: list = [int(student_id)]
        if job_code:
            sql += " AND job_code = ?"
            params.append(job_code)
        sql += " ORDER BY created_at ASC, id ASC"
        rows = conn.execute(sql, params).fetchall()
        job_names: dict[str, str] = {}
        codes = {r["job_code"] for r in rows}
        if codes:
            marks = ",".join("?" * len(codes))
            for jr in conn.execute(
                f"SELECT 职位编码, 职位名称 FROM jobs WHERE 职位编码 IN ({marks})", list(codes)
            ).fetchall():
                job_names[jr[0]] = jr[1]

    sessions: list[dict] = []
    weak_counter: Counter = Counter()
    dim_values: dict[str, list[float]] = {}
    for r in rows:
        try:
            overall = json.loads(r["overall_json"] or "{}")
        except ValueError:
            continue
        dims = {
            d.get("dimension"): d.get("score")
            for d in (overall.get("dimensions") or [])
            if d.get("dimension")
        }
        for key, value in dims.items():
            if isinstance(value, (int, float)):
                dim_values.setdefault(key, []).append(float(value))
        weak = overall.get("weak_skills") or []
        weak_counter.update(weak)
        sessions.append(
            {
                "session_id": r["id"],
                "job_code": r["job_code"],
                "职位名称": job_names.get(r["job_code"], r["job_code"]),
                "mode_label": _mode_label(r["mode"]),
                "difficulty_label": _difficulty_label(r["difficulty"] or "standard"),
                "overall_score": overall.get("overall_score"),
                "dimension_scores": dims,
                "weak_skills": weak,
                "created_at": r["created_at"],
            }
        )

    return {
        "student_id": int(student_id),
        "job_code": job_code or "",
        "total": len(sessions),
        "sessions": sessions,
        "average_dimensions": {
            k: round(sum(v) / len(v), 2) for k, v in dim_values.items() if v
        },
        "weak_skill_frequency": [
            {"skill": skill, "count": count}
            for skill, count in sorted(weak_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }
