"""Agent run 的内存事件日志：run 与连接解耦，SSE 重连带 `Last-Event-ID` 只补没发过的帧。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import deque
from collections.abc import Coroutine
from typing import Any, Final

from lab.core.errors import ConcurrencyLimitError

#: 条数与字节双上限：够覆盖一次断线，又不至于让长任务把内存吃光。
MAX_EVENTS: Final[int] = 2_000
MAX_BYTES: Final[int] = 2 * 1024 * 1024
#: 跑完的 run 保留这么久供重连补读终态；进程重启即丢。
RUN_TTL_S: Final[float] = 600.0
#: 同时存在的 run 上限，仅淘汰已结束的 run。
MAX_RUNS: Final[int] = 64


class AgentRun:
    """一次 `/v1/agent/chat` 的后台执行：按 `seq` 递增的帧日志 + 完成标记。"""

    def __init__(self, *, request_id: str, created: int, model: str) -> None:
        self.run_id = uuid.uuid4().hex
        self.request_id = request_id
        self.created = created
        self.model = model
        self.done = False
        self.cancel_requested = False
        self.task: asyncio.Task[None] | None = None
        self._events: deque[tuple[int, str]] = deque()
        self._bytes = 0
        self._seq = 0
        self._version = 0
        self._changed = asyncio.Event()

    @property
    def last_seq(self) -> int:
        return self._seq

    def publish(self, payload: str) -> None:
        """追加一帧已序列化的 JSON；超上限时丢最旧的。"""
        self._seq += 1
        seq = self._seq
        self._events.append((seq, payload))
        self._bytes += len(payload)
        while len(self._events) > MAX_EVENTS or self._bytes > MAX_BYTES:
            _, dropped = self._events.popleft()
            self._bytes -= len(dropped)
        self._notify()

    def finish(self) -> None:
        self.done = True
        self._notify()

    def events_after(self, seq: int) -> list[tuple[int, str]]:
        return [event for event in self._events if event[0] > seq]

    async def wait_change(self, timeout: float) -> None:
        """有新帧、跑完或超时后返回；`_events` 才是真相，唤醒丢了也不会漏帧。"""
        version = self._version
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wait_version(version), timeout)

    async def _wait_version(self, version: int) -> None:
        while self._version == version and not self.done:
            self._changed.clear()
            await self._changed.wait()

    def _notify(self) -> None:
        self._version += 1
        self._changed.set()


class AgentRunRegistry:
    """进程内的 run 表：开工登记、按 id 取、跑完保留一段时间。"""

    def __init__(self) -> None:
        self._runs: dict[str, AgentRun] = {}
        self._finished_at: dict[str, float] = {}

    def create(self, *, request_id: str, created: int, model: str) -> AgentRun:
        self.purge()
        if len(self._runs) >= MAX_RUNS:
            if not self._finished_at:
                raise ConcurrencyLimitError("任务运行数已达上限，请等待完成或取消已有任务")
            self._drop(min(self._finished_at, key=self._finished_at.__getitem__))
        run = AgentRun(request_id=request_id, created=created, model=model)
        self._runs[run.run_id] = run
        return run

    def start(self, run: AgentRun, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Attach work and record its terminal state even if cancelled before startup."""
        task = asyncio.create_task(work)
        run.task = task
        task.add_done_callback(lambda _: self.finish(run))
        return task

    def get(self, run_id: str) -> AgentRun | None:
        self.purge()
        return self._runs.get(run_id)

    def finish(self, run: AgentRun) -> None:
        run.finish()
        self._finished_at[run.run_id] = time.monotonic()

    def cancel(self, run: AgentRun) -> bool:
        """取消一条还在跑的 run：先写一帧告知订阅者，再取消后台任务。

        已是终态时返回 False（幂等：用户连点两次「停止」不该报错）。
        """
        if run.done or run.cancel_requested:
            return False
        run.cancel_requested = True
        run.publish(
            json.dumps(
                {
                    "type": "run_cancelled",
                    "id": run.request_id,
                    "created": run.created,
                    "model": run.model,
                },
                ensure_ascii=False,
            )
        )
        if run.task is None:
            self.finish(run)
        else:
            run.task.cancel()
        return True

    def purge(self) -> None:
        now = time.monotonic()
        for run_id, finished_at in list(self._finished_at.items()):
            if now - finished_at >= RUN_TTL_S:
                self._drop(run_id)

    def _drop(self, run_id: str) -> None:
        self._runs.pop(run_id, None)
        self._finished_at.pop(run_id, None)
