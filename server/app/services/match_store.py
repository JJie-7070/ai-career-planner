# -*- coding: utf-8 -*-
"""匹配结果持久化服务（扩展迭代 P0）。

match_results 是三处消费的统一地基：
- single：POST /api/match 单次匹配（api 层落库）
- compare：多岗位异步对比任务（一期B 逐岗位落库）
- matrix：群体洞察矩阵预计算（二期，batch_id 隔离批次）

约定：run_match 保持纯函数；报告生成路径不落库；list_match_history
默认排除 matrix（矩阵数据只经 /api/insights/matrix 按 batch_id 读取）。
"""

import json
import sqlite3

from server.app.core.db import ensure_match_results_table, get_conn


def save_match_result(
    conn: sqlite3.Connection,
    student_id: int,
    job_code: str,
    source: str,
    result: dict,
    batch_id: str = "",
) -> int:
    """落库一次匹配结果，返回记录 id。

    total/grade/weights 从 run_match 结果 dict 提取；result 全量存 JSON
    （matrix 场景由调用方先行裁剪证据链）。
    """
    ensure_match_results_table(conn)
    cur = conn.execute(
        "INSERT INTO match_results"
        " (student_id, job_code, source, batch_id, weights_json, result_json, total, grade)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            student_id,
            job_code,
            source,
            batch_id,
            json.dumps(result.get("weights_used", {}), ensure_ascii=False),
            json.dumps(result, ensure_ascii=False),
            float(result["总分"]),
            str(result.get("匹配等级", "")),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def _row_to_summary(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "student_id": row["student_id"],
        "job_code": row["job_code"],
        "source": row["source"],
        "batch_id": row["batch_id"],
        "total": row["total"],
        "grade": row["grade"],
        "created_at": row["created_at"],
    }


def list_match_history(
    student_id: int,
    job_code: str | None = None,
    source: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """匹配历史列表（不含 result_json 大字段）。

    source 过滤规则：缺省时排除 matrix；显式传 'matrix' 查矩阵批次明细；
    传 'single'/'compare' 精确过滤。
    """
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        where = ["student_id = ?"]
        params: list = [student_id]
        if job_code:
            where.append("job_code = ?")
            params.append(job_code)
        if source:
            where.append("source = ?")
            params.append(source)
        else:
            where.append("source != 'matrix'")
        params.append(int(limit))
        rows = conn.execute(
            "SELECT id, student_id, job_code, source, batch_id, total, grade, created_at"
            " FROM match_results WHERE " + " AND ".join(where) +
            " ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_summary(r) for r in rows]


def get_match_result(record_id: int) -> dict | None:
    """单条完整记录：摘要字段 + result（run_match 原始 dict）。"""
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        row = conn.execute(
            "SELECT id, student_id, job_code, source, batch_id, weights_json,"
            " result_json, total, grade, created_at FROM match_results WHERE id = ?",
            (record_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        **_row_to_summary(row),
        "weights": json.loads(row["weights_json"]),
        "result": json.loads(row["result_json"]),
    }


def get_latest_match(student_id: int, job_code: str) -> dict | None:
    """该学生该岗位最近一次 single/compare 记录（三期 3.1 差距分析用）。"""
    conn = get_conn()
    try:
        ensure_match_results_table(conn)
        row = conn.execute(
            "SELECT id FROM match_results"
            " WHERE student_id = ? AND job_code = ? AND source IN ('single', 'compare')"
            " ORDER BY id DESC LIMIT 1",
            (student_id, job_code),
        ).fetchone()
    finally:
        conn.close()
    return get_match_result(row["id"]) if row else None


def delete_by_student(conn: sqlite3.Connection, student_id: int) -> None:
    """级联删除：DELETE /api/students/{id} 时清除该学生全部匹配记录。"""
    ensure_match_results_table(conn)
    conn.execute("DELETE FROM match_results WHERE student_id = ?", (student_id,))
