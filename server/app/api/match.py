# -*- coding: utf-8 -*-
"""人岗匹配 API（SubTask 5.3；扩展迭代 P0 落库/历史 + 一期B 多岗位对比）。"""

import csv
import io

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response

from server.app.core.auth import get_optional_user
from server.app.core.db import get_conn
from server.app.core.errors import service_error
from server.app.core.ownership import assert_student_access
from server.app.models.match import MatchCompareRequest, MatchRequest
from server.app.services.match_store import get_match_result, list_match_history, save_match_result
from server.app.services.matching import DEFAULT_WEIGHTS, WEIGHT_PRESETS, run_match
from server.app.services.task_runner import submit_task

router = APIRouter(prefix="/api/match", tags=["match"])


@router.get("/weights")
def get_default_weights() -> dict:
    """四维默认权重 + 对比内置预设（前端滑杆初始化与快捷按钮）。"""
    return {"default_weights": DEFAULT_WEIGHTS, "presets": WEIGHT_PRESETS}


def _job_name(conn, job_code: str) -> str | None:
    row = conn.execute("SELECT 职位名称 FROM jobs WHERE 职位编码 = ?", (job_code,)).fetchone()
    return row["职位名称"] if row else None


@router.post("")
def match(req: MatchRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    assert_student_access(req.student_id, user)
    try:
        result = run_match(req.student_id, req.job_code, req.weights)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 LLM 长尾兜底等运行时失败
        raise service_error("匹配执行失败", exc)
    # P0：单次匹配落库（run_match 保持纯函数，报告路径不落库）
    conn = get_conn()
    try:
        record_id = save_match_result(conn, req.student_id, req.job_code, "single", result)
    finally:
        conn.close()
    return {**result, "match_result_id": record_id}


@router.post("/compare")
def compare(
    background_tasks: BackgroundTasks,
    req: MatchCompareRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """多岗位异步对比（一期B）：同步预校验 → match_compare 任务 → 前端轮询。"""
    assert_student_access(req.student_id, user)
    conn = get_conn()
    try:
        codes = list(dict.fromkeys(req.job_codes))  # 去重保序
        missing = [c for c in codes if conn.execute(
            "SELECT 1 FROM jobs WHERE 职位编码 = ?", (c,)
        ).fetchone() is None]
    finally:
        conn.close()
    if missing:
        raise HTTPException(status_code=404, detail=f"岗位不存在：{'、'.join(missing)}")

    task_id = submit_task(
        background_tasks,
        "match_compare",
        {"student_id": req.student_id, "job_codes": codes},
        lambda progress: _run_compare_task(codes, req.student_id, req.weights, progress),
    )
    return {"task_id": task_id, "type": "match_compare"}


def _run_compare_task(job_codes: list[str], student_id: int, weights, progress) -> dict:
    from server.app.services.match_compare import run_compare_task

    return run_compare_task(student_id, job_codes, weights, progress)


@router.get("/history")
def match_history(
    student_id: int,
    job_code: str | None = None,
    source: str | None = None,
    limit: int = 50,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """匹配历史列表（默认排除 matrix 矩阵批次）。"""
    assert_student_access(student_id, user)
    items = list_match_history(student_id, job_code=job_code, source=source, limit=limit)
    # 补充岗位名称，前端展示用
    conn = get_conn()
    try:
        for item in items:
            item["职位名称"] = _job_name(conn, item["job_code"]) or item["job_code"]
    finally:
        conn.close()
    return {"items": items}


SOURCE_LABELS = {"single": "单次匹配", "compare": "多岗位对比", "matrix": "方向矩阵"}
DIM_ORDER = ["基础要求", "职业技能", "职业素养", "发展潜力"]


@router.get("/history/export.csv")
def match_history_export(
    student_id: int = Query(..., gt=0),
    job_code: str | None = Query(None),
    source: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    user: dict | None = Depends(get_optional_user),
) -> Response:
    """匹配历史批量导出 CSV（P2-3）：UTF-8 BOM，Excel 可直接打开。"""
    assert_student_access(student_id, user)
    items = list_match_history(student_id, job_code=job_code, source=source, limit=limit)
    conn = get_conn()
    try:
        names = {it["job_code"]: (_job_name(conn, it["job_code"]) or it["job_code"]) for it in items}
    finally:
        conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["记录id", "匹配时间", "岗位", "来源", "总分", "匹配等级",
         *DIM_ORDER, "命中技能数", "缺失技能"]
    )
    for item in items:
        rec = get_match_result(item["id"]) or {}
        result = rec.get("result") or {}
        dims = {d.get("维度"): d.get("得分") for d in result.get("dimensions", [])}
        skills = result.get("技能匹配", {})
        writer.writerow(
            [
                item["id"],
                item["created_at"],
                names.get(item["job_code"], item["job_code"]),
                SOURCE_LABELS.get(item["source"], item["source"]),
                item["total"],
                item["grade"],
                *[dims.get(dim, "") for dim in DIM_ORDER],
                len(skills.get("matched_skills", [])),
                "、".join(skills.get("missing_skills", [])[:10]),
            ]
        )
    content = "\ufeff" + buf.getvalue()
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="match_history_{student_id}.csv"'
        },
    )


@router.get("/history/{record_id}")
def match_history_detail(record_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    """单条匹配记录完整证据链。"""
    data = get_match_result(record_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"匹配记录不存在：{record_id}")
    assert_student_access(data["student_id"], user)
    return data
