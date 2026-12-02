"""`lab.scheduler.store`：任务落盘与抢占式租约。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from lab.scheduler.store import SchedulerStore, describe_task


def _store(tmp_path: Path) -> SchedulerStore:
    return SchedulerStore(tmp_path / "scheduler.sqlite3")


def _make_due(path: Path, task_id: str) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE scheduled_runs SET next_run_at = ? WHERE id = ?", (time.time() - 1, task_id)
        )


def test_create_and_list_round_trip(tmp_path: Path) -> None:
    store = _store(tmp_path)

    task = store.create(name="晨报", prompt="总结今天的待办", rrule="RRULE:FREQ=DAILY;BYHOUR=9")

    assert task["id"]
    assert task["next_run_at"] > time.time()
    assert [item["id"] for item in store.tasks()] == [task["id"]]
    assert store.get(task["id"]) is not None
    assert describe_task(task) == "每 1 天 09:00"


def test_invalid_rrule_is_rejected_before_writing(tmp_path: Path) -> None:
    store = _store(tmp_path)

    try:
        store.create(name="", prompt="x", rrule="RRULE:FREQ=WEEKLY")
    except ValueError as exc:
        assert "日程不合法" in str(exc)
    else:  # pragma: no cover - 防御性断言
        raise AssertionError("非法 rrule 必须抛错")

    assert store.tasks() == []


def test_claim_takes_the_lease_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY")
    _make_due(tmp_path / "scheduler.sqlite3", task["id"])

    claimed = store.claim_due(lease_s=60.0)

    assert claimed is not None and claimed["id"] == task["id"]
    assert claimed["running"] == 1
    assert store.claim_due(lease_s=60.0) is None


def test_finish_releases_the_lease_and_schedules_the_next_run(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY;BYHOUR=9")
    _make_due(tmp_path / "scheduler.sqlite3", task["id"])
    store.claim_due()

    store.finish(task["id"], status="ok")

    row = store.get(task["id"])
    assert row is not None
    assert row["running"] == 0
    assert row["lease_until"] is None
    assert row["occurrences"] == 1
    assert row["attempts"] == 1
    assert row["next_run_at"] > time.time()
    assert [entry["status"] for entry in store.logs(task["id"])] == ["ok"]


def test_finish_records_the_failure_reason(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY")
    _make_due(tmp_path / "scheduler.sqlite3", task["id"])
    store.claim_due()

    store.finish(task["id"], status="error", detail="RuntimeError: boom")

    row = store.get(task["id"])
    assert row is not None
    assert row["last_error"] == "RuntimeError: boom"


def test_expired_lease_is_requeued_and_can_be_claimed_again(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY")
    path = tmp_path / "scheduler.sqlite3"
    _make_due(path, task["id"])
    store.claim_due(lease_s=60.0)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE scheduled_runs SET lease_until = ? WHERE id = ?", (time.time() - 1, task["id"])
        )

    assert store.requeue_expired() == 1
    claimed = store.claim_due()
    assert claimed is not None and claimed["id"] == task["id"]


def test_disable_pauses_the_task(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY")
    _make_due(tmp_path / "scheduler.sqlite3", task["id"])

    paused = store.set_enabled(task["id"], False)

    assert paused is not None and paused["enabled"] == 0
    assert store.claim_due() is None
    assert store.set_enabled(task["id"], True) is not None
    assert store.claim_due() is not None


def test_delete_removes_the_task_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task = store.create(name="", prompt="x", rrule="RRULE:FREQ=DAILY")

    assert store.delete(task["id"]) is True
    assert store.delete(task["id"]) is False
    assert store.get(task["id"]) is None
