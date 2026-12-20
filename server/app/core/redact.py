# -*- coding: utf-8 -*-
"""密钥与敏感信息脱敏：日志过滤器与接口错误摘要清洗。"""

import logging
import re

_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1***"),
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?key|secret[_-]?key|app[_-]?secret|auth[_-]?token|token|password)\s*[=:]\s*)[^\s,;\"'&]+"), r"\1***"),
    (re.compile(r"(?i)(Authorization\s*[=:]\s*)[^\s,;\"']+"), r"\1***"),
    (re.compile(r"(?i)(\"(?:api_key|authorization|token|secret)\"\s*:\s*\")[^\"]+"), r"\1***"),
]


def redact(text: object, limit: int = 500) -> str:
    """屏蔽文本中的疑似密钥，并截断过长内容。"""
    out = str(text or "")
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    out = out.strip()
    return out[:limit]


class RedactFilter(logging.Filter):
    """日志脱敏过滤器：不改变日志级别，只清洗消息体。"""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            msg = record.getMessage()
            cleaned = redact(msg, limit=4000)
            if cleaned != msg:
                record.msg = cleaned
                record.args = ()
        except Exception:  # noqa: BLE001 脱敏失败不得影响日志输出
            pass
        return True


def install_log_redaction() -> None:
    """给根日志器与 uvicorn 日志器挂载脱敏过滤器（幂等）。"""
    targets = [logging.getLogger(), logging.getLogger("uvicorn"), logging.getLogger("uvicorn.error")]
    targets.extend(logging.getLogger(name) for name in ("uvicorn.access", "dashscope", "websockets"))
    for logger in targets:
        if any(isinstance(f, RedactFilter) for f in logger.filters):
            continue
        logger.addFilter(RedactFilter())
