"""协作式截止时刻：让跑在线程里的工具自己停下来。
asyncio.wait_for 停不掉已在跑的线程（to_thread 共享线程池会被占满），只能让遍历循环自查、到点即停并明说结果不完整。
"""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import Iterator
from typing import Final

#: 当前这次工具调用的墙钟截止时刻（`time.monotonic()` 口径，`None` = 不设限）。
#: 用 `monotonic` 而不是 `time.time()`：墙钟被 NTP 回拨会让已到点的调用重新活过来。
CALL_DEADLINE: Final[contextvars.ContextVar[float | None]] = contextvars.ContextVar(
    "lab_call_deadline", default=None
)


@contextlib.contextmanager
def arm(seconds: float) -> Iterator[None]:
    """给当前上下文里的工具设一个墙钟截止时刻，退出时还原（必须用 with，漏了会误伤下一次调用）。"""
    token = CALL_DEADLINE.set(time.monotonic() + max(float(seconds), 0.0))
    try:
        yield
    finally:
        CALL_DEADLINE.reset(token)


def passed() -> bool:
    """这次调用是不是已经到点了。遍历循环每处理一个/一批条目查一次。"""
    deadline = CALL_DEADLINE.get()
    return deadline is not None and time.monotonic() >= deadline


__all__ = ["CALL_DEADLINE", "arm", "passed"]
