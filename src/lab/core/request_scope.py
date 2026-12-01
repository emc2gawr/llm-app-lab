"""请求级 ContextVar：让 client → 余额钩子这类深处代码读到当前 request_id。

只有 HTTP 请求作用域内才有值（CLI / 脚本直调拿到 None）；`asyncio.to_thread` 会 copy_context，工作线程天然读得到。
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
    """在这个作用域里设上 request_id，退出时必须 reset：uvicorn 复用 task，不还原会串到下个请求。"""
    token = _REQUEST_ID.set(request_id)
    try:
        yield
    finally:
        _REQUEST_ID.reset(token)


__all__ = ["bound", "current"]
