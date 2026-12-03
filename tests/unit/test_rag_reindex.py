"""重建索引：分块辅助函数与任务状态机（不碰数据库、不碰网络）。"""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from lab.api.rag_reindex_job import ReindexJob, get_reindex_job
from lab.rag.embedding.base import Embedder
from lab.rag.reindex import Progress, ReindexReport, StopCheck, _batches, embedding_meta

_MAX_TICKS = 500


def _fake_embedder() -> Embedder:
    class Fake:
        provider = "local"
        model = "m"
        dim = 3

    return cast(Embedder, Fake())


def test_embedding_meta_matches_document_meta_shape() -> None:
    assert embedding_meta(_fake_embedder()) == {
        "provider": "local",
        "model": "m",
        "dim": 3,
    }


def test_batches_covers_every_index_once() -> None:
    assert _batches(0, 10) == []
    assert _batches(5, 10) == [slice(0, 5)]
    assert _batches(10, 4) == [slice(0, 4), slice(4, 8), slice(8, 10)]
    assert _batches(3, 1) == [slice(0, 1), slice(1, 2), slice(2, 3)]


def test_batches_rejects_non_positive_size() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        _batches(3, 0)


async def _ok_runner(progress: Progress, should_stop: StopCheck) -> ReindexReport:
    progress(1, 2, 2)
    progress(2, 2, 5)
    return ReindexReport(documents=2, chunks=5, embedded=5)


async def _settle(job: ReindexJob) -> None:
    for _ in range(_MAX_TICKS):
        if job.snapshot().state != "running":
            return
        await asyncio.sleep(0)
    raise AssertionError("后台任务没有在预期节拍内结束")


async def test_job_runs_from_idle_to_done() -> None:
    job = ReindexJob(runner=_ok_runner)
    assert job.snapshot().state == "idle"

    started = job.start()
    assert started.state == "running"
    assert started.started_at is not None

    await _settle(job)
    snapshot = job.snapshot()
    assert snapshot.state == "done"
    assert (snapshot.documents, snapshot.done, snapshot.chunks) == (2, 2, 5)
    assert snapshot.failed == []
    assert snapshot.finished_at is not None


async def test_second_start_while_running_is_rejected() -> None:
    job = ReindexJob(runner=_ok_runner)
    job.start()
    with pytest.raises(RuntimeError, match="正在重建"):
        job.start()
    await _settle(job)


async def _cancellable_runner(progress: Progress, should_stop: StopCheck) -> ReindexReport:
    progress(0, 1, 0)
    while not should_stop():
        await asyncio.sleep(0)
    return ReindexReport(documents=1, chunks=3, embedded=0, cancelled=True)


async def test_cancel_stops_at_document_boundary() -> None:
    job = ReindexJob(runner=_cancellable_runner)
    job.start()
    for _ in range(_MAX_TICKS):
        if job.snapshot().documents == 1:
            break
        await asyncio.sleep(0)
    assert job.cancel().cancelling is True
    await _settle(job)
    assert job.snapshot().state == "cancelled"


def test_cancel_without_running_job_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="没有正在进行"):
        ReindexJob().cancel()


async def _failing_runner(progress: Progress, should_stop: StopCheck) -> ReindexReport:
    raise RuntimeError("上游 401")


async def test_runner_exception_becomes_failed_state() -> None:
    job = ReindexJob(runner=_failing_runner)
    job.start()
    await _settle(job)
    snapshot = job.snapshot()
    assert snapshot.state == "failed"
    assert snapshot.error is not None and "401" in snapshot.error


def test_get_reindex_job_returns_process_singleton() -> None:
    assert get_reindex_job() is get_reindex_job()
