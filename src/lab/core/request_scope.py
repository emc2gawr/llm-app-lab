"""请求级别的 ContextVar：让深处（client → 余额钩子）读到当前 request_id。

为什么用 ContextVar 而不是加参数：

- `LLMClient.complete()` 有六七个调用点（聊天、流式、抽取、ask、agent、脚本），
  加一个 `request_id` 参数就要全改签名，且脚本调用还得自己编一个；
- `asyncio.to_thread` 会 `copy_context()` 再丢线程池（`lab/agent/deadline.py`
  用同一条性质传调用期限），所以工作线程天然读得到 —— 不需要手动往下传。

边界很清楚：**只有 HTTP 请求作用域内才有值**。CLI、`run_agent` 脚本直调拿到
`None`，余额钩子照样能工作，只是那两条快照参与不了「单次花费」的配对。
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from typing import Final

_REQUEST_ID: Final[contextvars.ContextVar[str | None]] = contextvars.ContextVar(
    "lab_request_id",
    default=None,
)


def current() -> str | None:
    """当前请求的 id；不在请求作用域里时返回 None。"""
    return _REQUEST_ID.get()


@contextlib.contextmanager
def bound(request_id: str) -> Iterator[None]:
    """在这个作用域里把 request_id 设上，退出时还原。

    必须 reset：uvicorn 会复用同一个 task 处理同一连接上的下一个请求，
    不还原的话上一个请求的 id 会挂到下一个请求的日志/快照上。
    """
    token = _REQUEST_ID.set(request_id)
    try:
        yield
    finally:
        _REQUEST_ID.reset(token)


__all__ = ["bound", "current"]
