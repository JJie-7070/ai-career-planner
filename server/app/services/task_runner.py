# -*- coding: utf-8 -*-
"""异步任务执行服务（M2）。

基于 FastAPI BackgroundTasks + SQLite tasks 表：
- create_task：登记任务（pending）并返回 task_id
- execute_task：后台执行回调函数，按真实阶段更新 progress/stage，终态 done/error
- get_task：查询任务状态（不含 payload，供前端轮询）

进度语义（真实阶段，不做模拟进度）：
- student_profile：解析在请求内完成（同步校验），任务内为 LLM 抽取 → 评分 → 入库
- report：匹配计算 → 引用检索 → AI 生成 → 组装 → 完整性检查 → 入库
"""

import json
import logging
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable

from server.app.core.db import db_conn, ensure_tasks_table

_logger = logging.getLogger("app.tasks")

TaskHandler = Callable[[dict, Callable], dict]


class TaskExecutor(ABC):
    """异步任务执行器抽象（P1-3）。

    当前实现基于 FastAPI BackgroundTasks + SQLite tasks 表；未来多 worker 部署
    可替换为外部队列执行器（实现 submit / submit_detached 即可），业务层无需改动。
    """

    name = "base"

    @abstractmethod
    def submit(self, background_tasks, task_id: int, func: Callable) -> None:
        """把任务挂到请求生命周期执行（当前为 BackgroundTasks）。"""

    @abstractmethod
    def submit_detached(self, task_id: int, func: Callable) -> None:
        """脱离请求生命周期执行（Agent 工具等无 BackgroundTasks 上下文场景）。"""


class BackgroundTasksExecutor(TaskExecutor):
    name = "background_tasks"

    def submit(self, background_tasks, task_id: int, func: Callable) -> None:
        background_tasks.add_task(execute_task, task_id, func)

    def submit_detached(self, task_id: int, func: Callable) -> None:
        threading.Thread(target=execute_task, args=(task_id, func), daemon=True).start()


_executor: TaskExecutor = BackgroundTasksExecutor()

# 任务类型处理器注册表（可选）：新增任务类型时 register_task_type 声明后，
# submit_task(task_type, payload) 可省略 handler 参数，按 payload 自动执行。
_TASK_HANDLERS: dict[str, TaskHandler] = {}


def get_executor() -> TaskExecutor:
    return _executor


def set_executor(executor: TaskExecutor) -> TaskExecutor:
    """替换执行器（测试或切换外部队列实现）；返回旧执行器。"""
    global _executor
    old = _executor
    _executor = executor
    return old


def register_task_type(task_type: str):
    """任务类型注册装饰器：handler(payload, progress) -> result。"""

    def decorator(fn: TaskHandler) -> TaskHandler:
        if task_type in _TASK_HANDLERS:
            raise ValueError(f"重复注册任务类型：{task_type}")
        _TASK_HANDLERS[task_type] = fn
        return fn

    return decorator


def registered_task_types() -> list[str]:
    return sorted(_TASK_HANDLERS)


def _resolve_task_func(task_type: str, payload: dict, handler: Callable | None) -> Callable:
    if handler is not None:
        return handler
    registered = _TASK_HANDLERS.get(task_type)
    if registered is None:
        raise ValueError(f"未注册的任务类型：{task_type}")
    return lambda progress: registered(payload, progress)


def submit_task(background_tasks, task_type: str, payload: dict, handler: Callable | None = None) -> int:
    """统一任务提交入口（请求生命周期）：登记任务 + 交给当前执行器。"""
    func = _resolve_task_func(task_type, payload, handler)
    task_id = create_task(task_type, payload)
    _executor.submit(background_tasks, task_id, func)
    return task_id


def submit_task_detached(task_type: str, payload: dict, handler: Callable | None = None) -> int:
    """统一任务提交入口（脱离请求生命周期，Agent 工具使用）。"""
    func = _resolve_task_func(task_type, payload, handler)
    task_id = create_task(task_type, payload)
    _executor.submit_detached(task_id, func)
    return task_id


def create_task(task_type: str, payload: dict) -> int:
    """登记任务并返回 task_id。"""
    with db_conn() as conn:
        ensure_tasks_table(conn)
        cur = conn.execute(
            "INSERT INTO tasks (type, status, payload_json) VALUES (?, 'pending', ?)",
            (task_type, json.dumps(payload, ensure_ascii=False)),
        )
        return int(cur.lastrowid)


def update_progress(task_id: int, progress: int, stage: str = "") -> None:
    """更新真实阶段进度。失败不影响主流程（任务最终态会兜底更新），但必须留日志。"""
    try:
        with db_conn() as conn:
            conn.execute(
                "UPDATE tasks SET progress = ?, stage = ?, status = 'running',"
                " updated_at = datetime('now', 'localtime') WHERE id = ?",
                (int(progress), stage, task_id),
            )
    except sqlite3.Error as exc:
        _logger.warning("任务进度更新失败 task_id=%s progress=%s：%s", task_id, progress, exc)


def execute_task(task_id: int, func: Callable[[Callable], dict]) -> None:
    """BackgroundTasks 入口：执行 func(progress)，按终态落库。

    func 接收 progress 回调 (progress: int, stage: str) -> None，返回结果 dict（可 JSON 序列化）。
    """
    update_progress(task_id, 1, "任务开始")
    try:
        result = func(lambda p, s="": update_progress(task_id, p, s))
        with db_conn() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'done', progress = 100, stage = '完成',"
                " result_json = ?, updated_at = datetime('now', 'localtime') WHERE id = ?",
                (json.dumps(result, ensure_ascii=False), task_id),
            )
    except Exception as exc:  # noqa: BLE001 任务终态必须落库
        with db_conn() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'error', error = ?,"
                " updated_at = datetime('now', 'localtime') WHERE id = ?",
                (f"{type(exc).__name__}: {exc}", task_id),
            )


def get_task_payload(task_id: int) -> dict | None:
    """读取任务提交时记录的 payload（供资源归属校验使用，不对外接口透出）。"""
    with db_conn() as conn:
        ensure_tasks_table(conn)
        row = conn.execute("SELECT payload_json FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["payload_json"] or "{}")
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def get_task(task_id: int) -> dict | None:
    """查询任务状态（不含 payload）。"""
    with db_conn() as conn:
        ensure_tasks_table(conn)
        row = conn.execute(
            "SELECT id, type, status, progress, stage, result_json, error, created_at, updated_at"
            " FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "task_id": row["id"],
        "type": row["type"],
        "status": row["status"],
        "progress": row["progress"],
        "stage": row["stage"],
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "error": row["error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
