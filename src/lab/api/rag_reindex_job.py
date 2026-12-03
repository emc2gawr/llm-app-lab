"""重建索引的后台任务：进程内单例，状态给设置页轮询。

同一进程只允许一个任务在跑（部署本身是单 worker）；任务在文档边界检查取消，
所以点「取消」不会把某份文档写成半截。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal

from lab.core.config import get_settings
from lab.db.session import get_sessionmaker
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.reindex import Progress, ReindexReport, StopCheck, reembed_all
from lab.rag_settings import effective_settings

logger = logging.getLogger(__name__)

ReindexState = Literal["idle", "running", "done", "failed", "cancelled"]

#: 一次重建的执行体；测试注入假实现，不碰数据库与网络。
Runner = Callable[[Progress, StopCheck], Awaitable[ReindexReport]]


@dataclass(frozen=True, slots=True)
class ReindexSnapshot:
    """给 `GET` 用的只读快照；`state == "running"` 时 `done/documents` 是进度。"""

    state: ReindexState
    documents: int = 0
    done: int = 0
    chunks: int = 0
    embedded: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    error: str | None = None
    cancelling: bool = False
    started_at: str | None = None
    finished_at: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _run_with_defaults(on_progress: Progress, should_stop: StopCheck) -> ReindexReport:
    """生产实现：按当前生效设置造 embedder，逐文档重算。"""
    settings = effective_settings(get_settings())
    embedder = make_embedder(settings)
    factory = get_sessionmaker()
    async with factory() as session:
        return await reembed_all(
            session,
            embedder,
            batch_size=settings.embedding_batch_size,
            on_progress=on_progress,
            should_stop=should_stop,
        )


class ReindexJob:
    """一个进程一份；`start` 前 `state` 是 `idle`。"""

    def __init__(self, *, runner: Runner | None = None) -> None:
        self._runner: Runner = runner or _run_with_defaults
        self._task: asyncio.Task[None] | None = None
        self._stop = False
        self._snapshot = ReindexSnapshot(state="idle")

    def snapshot(self) -> ReindexSnapshot:
        return self._snapshot

    def start(self) -> ReindexSnapshot:
        """开一轮重建。已在跑时抛 `RuntimeError`，由端点翻成 409。"""
        if self._snapshot.state == "running":
            raise RuntimeError("索引正在重建，等这一轮结束或者先取消")
        self._stop = False
        self._snapshot = ReindexSnapshot(state="running", started_at=_now())
        self._task = asyncio.create_task(self._run())
        return self._snapshot

    def cancel(self) -> ReindexSnapshot:
        """请求停止：任务在下一个文档边界退出，期间状态仍是 `running`。"""
        if self._snapshot.state != "running":
            raise RuntimeError("没有正在进行的重建任务")
        self._stop = True
        self._snapshot = replace(self._snapshot, cancelling=True)
        return self._snapshot

    def _report(self, done: int, documents: int, embedded: int) -> None:
        self._snapshot = replace(self._snapshot, documents=documents, done=done, embedded=embedded)

    def _should_stop(self) -> bool:
        return self._stop

    async def _run(self) -> None:
        try:
            report = await self._runner(self._report, self._should_stop)
        except Exception as exc:  # noqa: BLE001 - 任务异常只写进状态，交给前端展示
            logger.exception("重建索引失败")
            self._snapshot = replace(
                self._snapshot,
                state="failed",
                error=f"{type(exc).__name__}: {exc}",
                finished_at=_now(),
            )
            return
        self._snapshot = replace(
            self._snapshot,
            state="cancelled" if report.cancelled else "done",
            documents=report.documents,
            done=report.documents,
            chunks=report.chunks,
            embedded=report.embedded,
            failed=report.failed,
            finished_at=_now(),
        )


_JOB = ReindexJob()


def get_reindex_job() -> ReindexJob:
    """FastAPI 依赖：测试用 `app.dependency_overrides` 换成带假 runner 的实例。"""
    return _JOB
