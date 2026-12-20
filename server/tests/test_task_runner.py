# -*- coding: utf-8 -*-
"""task_runner 任务生命周期测试（M2）。"""

import pytest

from server.app.services.task_runner import (
    BackgroundTasksExecutor,
    create_task,
    execute_task,
    get_executor,
    get_task,
    register_task_type,
    registered_task_types,
    set_executor,
    submit_task,
    submit_task_detached,
    update_progress,
)


class _FakeBackgroundTasks:
    def __init__(self):
        self.calls = []

    def add_task(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))

    def drain(self):
        for fn, args, kwargs in self.calls:
            fn(*args, **kwargs)
        self.calls.clear()


def test_submit_task_runs_through_executor():
    """P1-3：端到端统一提交入口 → 执行器 → tasks 表终态。"""
    bg = _FakeBackgroundTasks()
    task_id = submit_task(bg, "demo", {"x": 1}, lambda progress: (progress(50, "半程"), {"ok": True})[1])
    assert get_task(task_id)["status"] == "pending"
    bg.drain()
    final = get_task(task_id)
    assert final["status"] == "done" and final["result"] == {"ok": True}


def test_register_task_type_resolves_handler_by_payload():
    """P1-3：注册表按 task_type 解析 handler(payload, progress)。"""

    @register_task_type("demo_registered")
    def _handler(payload, progress):
        progress(60, "处理中")
        return {"echo": payload.get("value")}

    assert "demo_registered" in registered_task_types()
    bg = _FakeBackgroundTasks()
    task_id = submit_task(bg, "demo_registered", {"value": 7})
    bg.drain()
    assert get_task(task_id)["result"] == {"echo": 7}


def test_unregistered_task_type_fails_before_creating_task():
    bg = _FakeBackgroundTasks()
    with pytest.raises(ValueError, match="未注册"):
        submit_task(bg, "no_such_type", {})


def test_set_executor_is_swappable():
    """P1-3：执行器可替换为外部队列实现（此处用假实现验证调用路径）。"""

    class _FakeExecutor(BackgroundTasksExecutor):
        name = "fake"
        submit_calls = []

        def submit(self, background_tasks, task_id, func):
            self.submit_calls.append(("submit", task_id, func))

        def submit_detached(self, task_id, func):
            self.submit_calls.append(("detached", task_id, func))

    old = get_executor()
    fake = _FakeExecutor()
    set_executor(fake)
    try:
        bg = _FakeBackgroundTasks()
        t1 = submit_task(bg, "demo", {}, lambda p: {})
        t2 = submit_task_detached("demo", {}, lambda p: {})
        assert fake.submit_calls[0][0] == "submit" and fake.submit_calls[0][1] == t1
        assert fake.submit_calls[1][0] == "detached" and fake.submit_calls[1][1] == t2
    finally:
        set_executor(old)


def test_task_lifecycle_done():
    """任务正常执行：pending → running（进度推进）→ done + result 落库。"""
    task_id = create_task("test", {"foo": "bar"})
    assert task_id > 0

    def job(progress):
        progress(30, "阶段一")
        snapshot = get_task(task_id)
        assert snapshot["status"] == "running"
        assert snapshot["progress"] == 30
        assert snapshot["stage"] == "阶段一"
        progress(90, "阶段二")
        return {"value": 42}

    execute_task(task_id, job)
    final = get_task(task_id)
    assert final["status"] == "done"
    assert final["progress"] == 100
    assert final["result"] == {"value": 42}
    assert final["error"] == ""


def test_task_lifecycle_error():
    """任务抛异常：终态 error + 错误信息落库，不向前抛出。"""
    task_id = create_task("test", {})

    def job(progress):
        progress(10, "即将失败")
        raise RuntimeError("模拟失败")

    execute_task(task_id, job)  # 不应抛出
    final = get_task(task_id)
    assert final["status"] == "error"
    assert "模拟失败" in final["error"]


def test_get_task_missing():
    assert get_task(999999999) is None


def test_progress_out_of_range_clamped():
    """异常进度值（负数/超大）也应写入，由前端自行钳制显示。"""
    task_id = create_task("test", {})
    update_progress(task_id, 250, "异常进度")
    snapshot = get_task(task_id)
    assert snapshot["status"] == "running"
    assert snapshot["progress"] == 250
    assert snapshot["stage"] == "异常进度"
