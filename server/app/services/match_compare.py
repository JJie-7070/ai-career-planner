# -*- coding: utf-8 -*-
"""多岗位异步对比服务（扩展迭代一期B）。

复用 task_runner + run_match（完整口径含长尾兜底，对比是正式功能）；
逐岗位落库 match_results(source='compare')；单岗位失败记 error 条目
不中断整批；进度按岗位数真实推进。
"""

from server.app.core.db import get_conn
from server.app.services.match_store import save_match_result
from server.app.services.matching import run_match


def run_compare_task(student_id: int, job_codes: list[str], weights: dict | None, progress) -> dict:
    """对比任务主体：逐岗位 run_match → 落库 → 汇总。

    返回 {student_id, weights, items: [{job_code, 职位名称, match_result_id, 结果dict | error}]}。
    """
    items: list[dict] = []
    for i, code in enumerate(job_codes):
        progress(int(5 + 90 * i / len(job_codes)), f"匹配岗位 {i + 1}/{len(job_codes)}")
        try:
            result = run_match(student_id, code, weights)
        except Exception as exc:  # noqa: BLE001 单岗位失败不中断整批
            items.append({"job_code": code, "error": f"{type(exc).__name__}: {exc}"})
            continue
        conn = get_conn()
        try:
            record_id = save_match_result(conn, student_id, code, "compare", result)
        finally:
            conn.close()
        items.append({"job_code": code, "职位名称": result.get("职位名称", code),
                      "match_result_id": record_id, "result": result})
    progress(95, "汇总对比结果")
    return {"student_id": student_id, "items": items}
