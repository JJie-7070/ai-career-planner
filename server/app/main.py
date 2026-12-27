# -*- coding: utf-8 -*-
"""FastAPI 应用入口（Task 3 起步，后续路由按 Task 4~6 扩充）。

运行：python -m uvicorn server.app.main:app --reload --port 8000
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import logging
from contextlib import asynccontextmanager

from server.app.core.config import validate_config
from server.app.core.db import db_conn
from server.app.core.errors import install_exception_handlers
from server.app.core.migrations import apply_migrations
from server.app.core.redact import install_log_redaction
from server.app.api.jobs import router as jobs_router
from server.app.api.students import router as students_router
from server.app.api.match import router as match_router
from server.app.api.reports import router as reports_router
from server.app.api.tasks import router as tasks_router
from server.app.api.insights import router as insights_router
from server.app.api.advice import router as advice_router
from server.app.api.plans import router as plans_router
from server.app.api.agent import router as agent_router
from server.app.api.auth import router as auth_router
from server.app.api.resumes import router as resumes_router
from server.app.api.interview import router as interview_router
from server.app.api.interview_realtime import router as interview_realtime_router
from server.app.api.observability import router as observability_router

install_log_redaction()
_startup_logger = logging.getLogger("app.startup")
for _warning in validate_config():
    _startup_logger.warning("[启动自检] %s", _warning)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时自动应用未执行的数据库迁移（幂等；失败仅记录不阻断启动）。"""
    try:
        with db_conn() as conn:
            applied = apply_migrations(conn)
        if applied:
            _startup_logger.info("数据库迁移已应用：%s", applied)
    except Exception as exc:  # noqa: BLE001 迁移失败不阻断启动，由日志暴露
        _startup_logger.error("数据库迁移失败：%s: %s", type(exc).__name__, exc)
    try:
        from server.app.core.config import get_env  # noqa: PLC0415

        if get_env("ANSWER_GUARD_MODE", "qwen3").lower() in ("shadow", "qwen3"):
            from server.app.services import answer_guard_qwen3  # noqa: PLC0415

            answer_guard_qwen3.warmup()
            _startup_logger.info("回答守卫 Qwen3 模型后台预加载已触发")
    except Exception as exc:  # noqa: BLE001 预加载失败不阻断启动
        _startup_logger.warning("回答守卫 Qwen3 预加载触发失败：%s: %s", type(exc).__name__, exc)
    yield


app = FastAPI(title="基于 AI 的大学生职业规划智能体", version="0.1.0", lifespan=lifespan)
install_exception_handlers(app)

# 开发期放开跨域（前端 Vite 默认 5173）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(jobs_router)
app.include_router(students_router)
app.include_router(match_router)
app.include_router(reports_router)
app.include_router(tasks_router)
app.include_router(insights_router)
app.include_router(advice_router)
app.include_router(plans_router)
app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(resumes_router)
app.include_router(interview_router)
app.include_router(interview_realtime_router)
app.include_router(observability_router)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}
