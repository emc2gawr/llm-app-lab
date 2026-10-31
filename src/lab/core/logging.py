"""W1-D3 / W3-D2：统一日志；W3 增加可切换的 JSON 结构化格式。

两种模式：
- 人读（默认，CLI/本地）：`2026-10-31 20:30:00 | INFO | lab.api.access | ...`
- 机器读（API/生产）：一行一个 JSON，字段固定，方便 Loki/ELK 检索。

为什么不直接引入 structlog：
当前只需要“固定字段 + JSON 序列化”，标准库 `logging.Formatter` 足够；
少一个依赖，也能在面试时讲清楚 formatter / handler / logger 的关系。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

# LogRecord 自带字段，不能当业务 extra 重复输出。
_RESERVED_ATTRS = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "message",
    "module",
    "msecs",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "taskName",
    "thread",
    "threadName",
}


class JsonFormatter(logging.Formatter):
    """把一条 LogRecord 渲染成单行 JSON。

    业务字段通过 `logger.info(..., extra={"request_id": ...})` 传入，
    formatter 会自动把它们合并到 JSON 顶层；这样日志平台可以直接按字段过滤。
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # 合并 extra：跳过 LogRecord 保留字段和私有字段。
        for key, value in record.__dict__.items():
            if key in _RESERVED_ATTRS or key.startswith("_"):
                continue
            payload[key] = value

        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack_info"] = self.formatStack(record.stack_info)

        # default=str 兜底：extra 里如果混入 Decimal/Path 等非 JSON 类型，也不让日志炸掉。
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO", *, json_format: bool = False) -> None:
    """配置根 logger。

    `force=True` 保证多次调用不叠加 handler（测试/热重载都安全）。
    API 入口传 `json_format=True`；CLI 保持人读格式，避免把终端输出变成 JSON。
    """
    handler = logging.StreamHandler()
    if json_format:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
