# -*- coding: utf-8 -*-
"""统一业务异常与对外错误脱敏。

约定：
- 业务可预期错误（参数非法、不存在、越权）继续使用 HTTPException 并返回明确中文提示；
- 上游 LLM / 未预期运行时异常不得把原始异常文本返回前端，统一走 service_error()：
  对外只给友好文案，原始细节（已脱敏）仅写服务端日志。
"""

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from server.app.core.redact import redact

_logger = logging.getLogger("app.api")


def service_error(prefix: str, exc: Exception, status_code: int = 502) -> HTTPException:
    """上游/运行时异常 → 对外友好文案；原始异常脱敏后仅写服务端日志。"""
    _logger.error("%s：%s: %s", prefix, type(exc).__name__, redact(exc, limit=1000))
    return HTTPException(status_code=status_code, detail=f"{prefix}，请稍后重试")


def install_exception_handlers(app: FastAPI) -> None:
    """兜底未处理异常：返回统一 JSON，不泄露堆栈或内部细节。"""

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):  # noqa: ANN202
        _logger.error(
            "未处理异常 %s %s：%s: %s",
            request.method,
            request.url.path,
            type(exc).__name__,
            redact(exc, limit=1000),
        )
        return JSONResponse(status_code=500, content={"detail": "服务器内部错误，请稍后重试"})
