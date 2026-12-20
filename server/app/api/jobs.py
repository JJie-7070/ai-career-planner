# -*- coding: utf-8 -*-
"""岗位画像与图谱 API（SubTask 3.5）。

- GET /api/jobs/portraits        画像分页列表（关联 jobs 基本信息，支持关键词/行业过滤）
- GET /api/jobs/portraits/{code} 单个画像详情（完整 JSON）
- GET /api/jobs/graph            图谱节点与边（晋升/换岗，节点带画像覆盖标记）
"""

import json

from fastapi import APIRouter, HTTPException, Query

from server.app.core.db import get_conn

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

# 学生端职业图谱过滤：剔除销售/客服/运营/律师等非 CS 噪声节点，保留技术线与项目管理方向
GRAPH_EXCLUDE_KEYWORDS = (
    "销售", "电话", "客服", "运营", "审核", "律师", "法务", "BD", "大客户",
    "商务", "行政", "人事", "财务", "会计", "专员", "助理",
)


def _student_graph_allowed(title: str) -> bool:
    title = (title or "").strip()
    if title == "项目经理/主管":
        return True
    return bool(title) and not any(k in title for k in GRAPH_EXCLUDE_KEYWORDS)


@router.get("/portraits")
def list_portraits(
    keyword: str = Query("", description="按职位名称模糊搜索"),
    industry: str = Query("", description="按行业模糊搜索"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    where, params = ["j.职位描述 != ''"], []
    if keyword:
        where.append("j.职位名称 LIKE ?")
        params.append(f"%{keyword}%")
    if industry:
        where.append("j.所属行业 LIKE ?")
        params.append(f"%{industry}%")
    where_sql = " AND ".join(where)

    conn = get_conn()
    total = conn.execute(
        f"SELECT COUNT(*) FROM job_portraits p JOIN jobs j ON p.job_code = j.职位编码 WHERE {where_sql}",
        params,
    ).fetchone()[0]
    rows = conn.execute(
        f"SELECT p.job_code, p.is_calibrated, j.职位名称, j.工作地址, j.薪资范围, "
        f"j.所属行业, j.人员规模, j.公司全称 "
        f"FROM job_portraits p JOIN jobs j ON p.job_code = j.职位编码 "
        f"WHERE {where_sql} ORDER BY p.is_calibrated DESC, j.id LIMIT ? OFFSET ?",
        [*params, page_size, (page - 1) * page_size],
    ).fetchall()
    conn.close()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [dict(r) for r in rows],
    }


@router.get("/portraits/{job_code}")
def get_portrait(job_code: str) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT p.portrait_json, p.is_calibrated, p.created_at, j.* "
        "FROM job_portraits p JOIN jobs j ON p.job_code = j.职位编码 WHERE p.job_code = ?",
        (job_code,),
    ).fetchone()
    conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"画像不存在：{job_code}")
    data = dict(row)
    data["portrait"] = json.loads(data.pop("portrait_json"))
    return data


@router.get("/graph")
def get_graph() -> dict:
    conn = get_conn()
    edges = [
        dict(r)
        for r in conn.execute(
            "SELECT edge_type, from_job, to_job, note FROM graph_edges ORDER BY edge_type, from_job"
        ).fetchall()
        if _student_graph_allowed(r["from_job"]) and _student_graph_allowed(r["to_job"])
    ]
    # 节点 = 全部边端点去重；度数按换岗边（出+入）统计
    lateral_degree: dict[str, int] = {}
    nodes_set: set[str] = set()
    for e in edges:
        nodes_set.update((e["from_job"], e["to_job"]))
        if e["edge_type"] == "换岗":
            lateral_degree[e["from_job"]] = lateral_degree.get(e["from_job"], 0) + 1
            lateral_degree[e["to_job"]] = lateral_degree.get(e["to_job"], 0) + 1

    # 各职位名称的画像数量（判断节点是否可点击查看画像）
    coverage = {
        r["职位名称"]: r["c"]
        for r in conn.execute(
            "SELECT j.职位名称, COUNT(*) c FROM job_portraits p "
            "JOIN jobs j ON p.job_code = j.职位编码 "
            f"WHERE j.职位名称 IN ({','.join('?' * len(nodes_set))}) GROUP BY j.职位名称",
            sorted(nodes_set),
        ).fetchall()
    }
    calibrated_names = {
        r["职位名称"]
        for r in conn.execute(
            "SELECT DISTINCT j.职位名称 FROM job_portraits p "
            "JOIN jobs j ON p.job_code = j.职位编码 WHERE p.is_calibrated = 1"
        ).fetchall()
    }
    conn.close()
    nodes = [
        {
            "name": n,
            "lateral_degree": lateral_degree.get(n, 0),
            "portrait_count": coverage.get(n, 0),
            "calibrated": n in calibrated_names,
        }
        for n in sorted(nodes_set)
    ]
    return {"nodes": nodes, "edges": edges}
