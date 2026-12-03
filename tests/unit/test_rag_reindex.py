"""重建索引：分块辅助函数与任务状态机（不碰数据库、不碰网络）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

import lab.rag.reindex as reindex_mod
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


class _FakeSession:
    """只够 `reembed_all` 用的会话替身：返回文档行、按 id 取文档、记下提交。"""

    def __init__(self, rows: list[Any], documents: dict[str, Any], commits: list[str]) -> None:
        self._rows = rows
        self._documents = documents
        self._commits = commits

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def execute(self, _statement: object) -> Any:
        return SimpleNamespace(all=lambda: self._rows)

    async def get(self, _model: object, key: str) -> Any:
        return self._documents.get(key)

    async def commit(self) -> None:
        self._commits.append("committed")


def test_reembed_all_survives_a_failed_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """单篇失败只记进 `failed`，后面的文档继续；每篇一个会话，坏连接不会连坐。"""
    rows = [("a", "a.docx"), ("b", "b.docx"), ("c", "c.docx")]
    documents = {doc_id: SimpleNamespace(id=doc_id) for doc_id, _ in rows}
    commits: list[str] = []

    async def fake_reembed(
        _session: object, document: Any, _embedder: Embedder, *, batch_size: int = 10
    ) -> int:
        assert batch_size == 10
        if document.id == "b":
            raise RuntimeError("上游 400")
        return 3

    monkeypatch.setattr(reindex_mod, "reembed_document", fake_reembed)

    report = asyncio.run(
        reindex_mod.reembed_all(
            lambda: _FakeSession(rows, documents, commits),  # type: ignore[arg-type]
            _fake_embedder(),
        )
    )

    assert report.documents == 3
    assert (report.chunks, report.embedded) == (6, 6)
    assert report.failed == [("b.docx", "RuntimeError: 上游 400")]
    assert report.cancelled is False
    assert commits == ["committed", "committed"]
