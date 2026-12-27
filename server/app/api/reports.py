# -*- coding: utf-8 -*-
"""生涯报告 API（SubTask 6.2 / 6.3）。

- POST   /api/reports                 生成报告（匹配→图谱→引用→LLM）并入库
- GET    /api/reports                 报告列表（可按 student_id 过滤）
- GET    /api/reports/{id}            报告详情
- PATCH  /api/reports/{id}            手动编辑（部分字段合并 + 重新完整性检查）
- POST   /api/reports/{id}/polish     LLM 润色指定章节并保存
- GET    /api/reports/{id}/export     导出 Word（python-docx）
"""

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, ValidationError

from server.app.core.auth import get_optional_user
from server.app.core.db import get_conn
from server.app.core.errors import service_error
from server.app.core.ownership import accessible_student_ids, assert_student_access
from server.app.models.report import CareerReport
from server.app.services.docx_export import MEDIA_TYPE, export_docx
from server.app.services.match_store import get_match_result
from server.app.services.report import (
    check_completeness,
    compare_report_version,
    delete_report,
    generate_report,
    get_report,
    get_report_version,
    list_report_versions,
    list_reports,
    polish_report_section,
    save_report,
    update_report,
)
from server.app.services.task_runner import submit_task

router = APIRouter(prefix="/api/reports", tags=["reports"])


class ReportCreateRequest(BaseModel):
    """报告生成请求：学生 + 岗位 + 可选自定义权重。"""

    student_id: int = Field(description="students 表 id")
    job_code: str = Field(description="职位编码")
    weights: dict[str, float] | None = Field(
        default=None, description="四维权重，留空用默认 0.2/0.4/0.2/0.2"
    )
    match_result_id: int | None = Field(
        default=None, description="复用已落库的匹配结果 id（需与 student_id/job_code 一致；留空则现场重新匹配）"
    )


class ReportUpdateRequest(BaseModel):
    """手动编辑请求：仅提交要修改的顶层章节（整章替换）。"""

    标题: str | None = None
    学生概况: str | None = None
    匹配分析: dict | None = None
    职业目标与路径: dict | None = None
    行动计划: list | None = None
    评估与调整: dict | None = None
    成长资源包: dict | None = None


class PolishRequest(BaseModel):
    """润色请求：指定章节。"""

    section: Literal["学生概况", "行动计划", "维度解读"]


def _run_report_task(
    student_id: int, job_code: str, weights: dict | None, progress, match_result_id: int | None = None
) -> dict:
    """报告任务主体：生成 → 完整性检查 → 入库，返回与旧同步接口一致的结构。"""
    # 仅当匹配记录确属该学生与岗位时才关联，避免把其它岗位/学生的快照写进报告
    effective_match_id = 0
    if match_result_id:
        record = get_match_result(int(match_result_id))
        if record and int(record["student_id"]) == int(student_id) and record["job_code"] == job_code:
            effective_match_id = int(match_result_id)
    report = generate_report(
        student_id, job_code, weights, progress=progress,
        match_result_id=effective_match_id or None,
    )
    progress(95, "检查报告完整性并保存")
    completeness = check_completeness(report)
    report_id = save_report(
        student_id, job_code, report, completeness, match_result_id=effective_match_id
    )
    return {"id": report_id, "report": report.model_dump(), "completeness": completeness}


@router.post("")
def create_report(
    background_tasks: BackgroundTasks,
    req: ReportCreateRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    # 同步预校验：学生归属/存在性与岗位存在性快速失败，避免任务跑一半才报错
    assert_student_access(req.student_id, user)
    conn = get_conn()
    try:
        job = conn.execute("SELECT 1 FROM jobs WHERE 职位编码 = ?", (req.job_code,)).fetchone()
    finally:
        conn.close()
    if job is None:
        raise HTTPException(status_code=404, detail=f"岗位不存在或无画像数据：{req.job_code}")

    task_id = submit_task(
        background_tasks,
        "report",
        req.model_dump(),
        lambda progress: _run_report_task(
            req.student_id, req.job_code, req.weights, progress, req.match_result_id
        ),
    )
    return {"task_id": task_id, "type": "report"}


@router.get("")
def list_all(
    student_id: int | None = Query(None),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    if student_id is not None:
        assert_student_access(student_id, user)
        return {"items": list_reports(student_id)}
    return {"items": list_reports(student_ids=accessible_student_ids(user))}


@router.get("/{report_id}")
def get_one(report_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    data = get_report(report_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(data["student_id"], user)
    return data


@router.delete("/{report_id}")
def remove_report(report_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    current = get_report(report_id)
    if current is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(current["student_id"], user)
    if not delete_report(report_id):
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    return {"deleted": True}


@router.patch("/{report_id}")
def patch_report(
    report_id: int,
    req: ReportUpdateRequest,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    current = get_report(report_id)
    if current is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(current["student_id"], user)
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="未提供任何要修改的章节")
    try:
        report, completeness = update_report(report_id, updates)
    except ValidationError:
        raise HTTPException(status_code=422, detail="报告内容结构不合法，请检查提交的章节字段")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"report": report.model_dump(), "completeness": completeness}


@router.post("/{report_id}/polish")
def polish(report_id: int, req: PolishRequest, user: dict | None = Depends(get_optional_user)) -> dict:
    data = get_report(report_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(data["student_id"], user)
    try:
        report = polish_report_section(CareerReport.model_validate(data["report"]), req.section)
    except ValidationError:
        raise HTTPException(status_code=400, detail="润色结果格式校验失败，请稍后重试")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 上游/运行时异常统一脱敏
        raise service_error("润色失败", exc)
    completeness = check_completeness(report)
    # 复用 update_report 的落库逻辑：整体内容替换（修改前内容进入版本快照，来源标记为润色）
    _, completeness = update_report(report_id, report.model_dump(), source="polish")
    return {"report": report.model_dump(), "completeness": completeness}


@router.get("/{report_id}/versions")
def versions(report_id: int, user: dict | None = Depends(get_optional_user)) -> dict:
    """报告历史版本列表（P2-3：每次编辑/润色前的旧内容快照）。"""
    current = get_report(report_id)
    if current is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(current["student_id"], user)
    return {
        "report_id": report_id,
        "current": {"title": current["title"], "updated_at": current["updated_at"]},
        "items": list_report_versions(report_id),
    }


@router.get("/{report_id}/versions/{version_id}")
def version_detail(
    report_id: int,
    version_id: int,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    current = get_report(report_id)
    if current is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(current["student_id"], user)
    data = get_report_version(report_id, version_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"报告版本不存在：{version_id}")
    return data


@router.get("/{report_id}/compare")
def compare_version(
    report_id: int,
    version_id: int = Query(..., description="历史版本 id"),
    user: dict | None = Depends(get_optional_user),
) -> dict:
    """历史版本 vs 当前版本：按顶层章节给出变化与篇幅差异。"""
    current = get_report(report_id)
    if current is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(current["student_id"], user)
    data = compare_report_version(report_id, version_id)
    if data is None:
        raise HTTPException(status_code=404, detail="报告或版本不存在")
    return data


@router.get("/{report_id}/export")
def export(report_id: int, user: dict | None = Depends(get_optional_user)) -> Response:
    data = get_report(report_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"报告不存在：{report_id}")
    assert_student_access(data["student_id"], user)
    content = export_docx(
        CareerReport.model_validate(data["report"]),
        created_at=data["created_at"],
        company_fullname=data.get("公司全称", ""),
    )
    return Response(
        content=content,
        media_type=MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=career_report_{report_id}.docx"},
    )
