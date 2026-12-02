"""定时任务的调度循环：抢占到期任务 → 交给执行器 → 收尾排下一次。

循环本身不碰业务库；执行器可注入（默认只记日志），真正跑 agent 轮次由应用装配。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any, Final

from lab.core.logging import get_logger
from lab.scheduler.store import SchedulerStore

logger = get_logger("lab.scheduler")

#: 执行器：拿到一条已上租约的任务，负责真正干活；抛异常会被记成 error 并照常排下一次。
Executor = Callable[[dict[str, Any]], Awaitable[None]]

#: 扫描间隔与租约时长：租约远大于一次执行的预期耗时，进程被杀后 60s 内会被别人重抢。
TICK_S: Final[float] = 5.0
LEASE_S: Final[float] = 60.0


async def record_only(task: dict[str, Any]) -> None:
    """默认执行器：什么也不做，只让租约/排队/重试这套机制可观测。"""


class SchedulerRunner:
    """进程内调度器；`start`/`stop` 幂等，关停时不留下未取消的任务。"""

    def __init__(
        self,
        store: SchedulerStore,
        *,
        executor: Executor = record_only,
        tick_s: float = TICK_S,
        lease_s: float = LEASE_S,
    ) -> None:
        self._store = store
        self._executor = executor
        self._tick_s = tick_s
        self._lease_s = lease_s
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 —— 单轮失败不能让调度器整个死掉
                logger.exception("定时任务扫描失败，下一轮继续")

    async def tick(self) -> None:
        """跑一轮：先释放过期租约，再把当前到期的任务逐个执行。"""
        self._store.requeue_expired()
        claimed: set[str] = set()
        while True:
            task = self._store.claim_due(lease_s=self._lease_s)
            if task is None or task["id"] in claimed:
                return
            claimed.add(task["id"])
            await self._dispatch(task)

    async def _dispatch(self, task: dict[str, Any]) -> None:
        try:
            await self._executor(task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 执行失败要落库，不能只打日志
            logger.exception("定时任务执行失败：%s", task["id"])
            self._store.finish(task["id"], status="error", detail=f"{type(exc).__name__}: {exc}")
        else:
            self._store.finish(task["id"], status="ok")
