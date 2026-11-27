"""协作式截止时刻：让跑在线程里的工具**自己**停下来。

## 为什么需要这个文件

`asyncio.wait_for` 只能放弃**等待**，停不掉已经跑起来的线程。而这一层的工具几乎
全部走 `asyncio.to_thread`（读文件、列目录、跑代码都是阻塞调用，不能在事件循环里
直接做）—— 于是「工具超时」过去只意味着**我们不等了**，那个线程还在扫目录。

这不是洁癖问题。`asyncio.to_thread` 用的是**共享**默认线程池，上限
`min(32, cpu+4)`。几个超时的目录遍历就能把它占满，之后进程里任何 `to_thread`
都要排队 —— 症状是「服务整体变慢」，但没有任何一处日志说得出原因。超时越"成功"，
后面越糟。

## 能做到什么，做不到什么

能做到的是**协作式**停止：调用方在这里设一个截止时刻，工具在遍历循环里每处理
一批条目查一次，到点就收尾，并在返回的正文里明写「结果不完整」。做不到的是
**强制杀死** —— Python 没有办法打断一个正在 `stat()` 的线程。所以这里不假装
能做到，只做能做的部分，并且让「结果不完整」这件事对模型可见。

## 为什么用 `ContextVar`

`asyncio.to_thread` 会 `contextvars.copy_context()` 再把函数丢进线程池，所以
在任务上下文里设的值，工作线程里读得到。这样调用方（agent 循环）只需要设一次
截止时刻，不必把参数一路透传到每个工具函数签名上 —— 那些签名是发给模型的
schema，多一个内部参数就会多一个模型会尝试填的字段。
"""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import Iterator
from typing import Final

#: 当前这次工具调用的墙钟截止时刻（`time.monotonic()` 口径，`None` = 不设限）。
#:
#: 用 `monotonic` 而不是 `time.time()`：墙钟会被 NTP 校正往回调，那会让一个
#: 已经到点的调用重新"活过来"。
CALL_DEADLINE: Final[contextvars.ContextVar[float | None]] = contextvars.ContextVar(
    "lab_call_deadline", default=None
)


@contextlib.contextmanager
def arm(seconds: float) -> Iterator[None]:
    """给当前上下文里的工具设一个墙钟截止时刻，退出时还原。

    用上下文管理器而不是裸 `set()`：`reset` 保证一个调用的截止时刻不会漏到下一个
    调用上（漏了的话，第二个调用会立刻以为超时，然后返回一个空结果 —— 那比超时
    本身更难查）。
    """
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
