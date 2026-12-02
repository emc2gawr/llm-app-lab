"""定时任务落盘：任务表、触发记录、以及「抢占式 lease」。

用独立 SQLite 文件（`data/scheduler.sqlite3`），不参与业务库迁移：
`claim_due` 用 `BEGIN IMMEDIATE` + 条件更新，多进程抢同一条只会有一个成功。
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from lab.core.schedule import ScheduleSpec, describe, next_occurrence, parse
from lab.paths import app_data_dir

#: 表结构；任务不删历史，触发记录单独一张表。
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduled_runs (
    id          TEXT PRIMARY KEY,
    name        TEXT    NOT NULL DEFAULT '',
    prompt      TEXT    NOT NULL,
    rrule       TEXT    NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL    NOT NULL,
    next_run_at REAL,
    lease_until REAL,
    running     INTEGER NOT NULL DEFAULT 0,
    attempts    INTEGER NOT NULL DEFAULT 0,
    occurrences INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT    NOT NULL DEFAULT '',
    last_run_at REAL
);
CREATE INDEX IF NOT EXISTS ix_scheduled_runs_next ON scheduled_runs (next_run_at);
CREATE TABLE IF NOT EXISTS scheduled_run_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT    NOT NULL,
    at      REAL    NOT NULL,
    status  TEXT    NOT NULL,
    detail  TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_scheduled_run_log_task ON scheduled_run_log (task_id, at);
"""

_BUSY_TIMEOUT_S: Final[float] = 5.0


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class SchedulerStore:
    """定时任务与触发记录；所有方法互斥，读也走事务，避免文件和内存不一致。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or app_data_dir() / "scheduler.sqlite3"
        self._lock = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Any:
        conn = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _spec(self, task: dict[str, Any]) -> ScheduleSpec:
        base = parse(task["rrule"])
        return ScheduleSpec(
            freq=base.freq,
            hour=base.hour,
            minute=base.minute,
            interval=base.interval,
            count=base.count,
            until=base.until,
            occurrences=int(task["occurrences"]),
        )

    def create(self, *, name: str, prompt: str, rrule: str) -> dict[str, Any]:
        """建任务并算出下一次触发；rrule 非法就直接抛 ValueError（不落半条数据）。"""
        spec = parse(rrule)
        now = time.time()
        next_run = next_occurrence(spec, after=_utc(now))
        task_id = uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO scheduled_runs (id, name, prompt, rrule, enabled, created_at, next_run_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (task_id, name, prompt, rrule, now, next_run.timestamp() if next_run else None),
            )
        task = self.get(task_id)
        assert task is not None
        return task

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            return _row(
                conn.execute("SELECT * FROM scheduled_runs WHERE id = ?", (task_id,)).fetchone()
            )

    def tasks(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM scheduled_runs ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]

    def delete(self, task_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM scheduled_runs WHERE id = ?", (task_id,))
        return cursor.rowcount > 0

    def set_enabled(self, task_id: str, enabled: bool) -> dict[str, Any] | None:
        task = self.get(task_id)
        if task is None:
            return None
        next_run_at = task["next_run_at"]
        if enabled and next_run_at is None:
            spec = self._spec(task)
            moment = next_occurrence(spec, after=_utc(time.time()))
            next_run_at = moment.timestamp() if moment else None
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE scheduled_runs SET enabled = ?, next_run_at = ? WHERE id = ?",
                (1 if enabled else 0, next_run_at, task_id),
            )
        return self.get(task_id)

    def claim_due(
        self, *, now: float | None = None, lease_s: float = 60.0
    ) -> dict[str, Any] | None:
        """抢一条到期的任务并上租约；抢不到返回 None。"""
        moment = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM scheduled_runs "
                "WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ? "
                "AND (lease_until IS NULL OR lease_until < ?) "
                "ORDER BY next_run_at LIMIT 1",
                (moment, moment),
            ).fetchone()
            if row is None:
                return None
            task_id = row["id"]
            cursor = conn.execute(
                "UPDATE scheduled_runs SET lease_until = ?, running = 1 WHERE id = ?",
                (moment + lease_s, task_id),
            )
            if cursor.rowcount != 1:
                return None
        task = self.get(task_id)
        return task

    def finish(
        self,
        task_id: str,
        *,
        status: str,
        detail: str = "",
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """收尾一次触发：释放租约、累计次数、排下一次。"""
        moment = time.time() if now is None else now
        task = self.get(task_id)
        if task is None:
            return None
        occurrences = int(task["occurrences"]) + 1
        spec = self._spec(task)
        spec = ScheduleSpec(
            freq=spec.freq,
            hour=spec.hour,
            minute=spec.minute,
            interval=spec.interval,
            count=spec.count,
            until=spec.until,
            occurrences=occurrences,
        )
        nxt = next_occurrence(spec, after=_utc(moment))
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE scheduled_runs SET lease_until = NULL, running = 0, attempts = attempts + 1, "
                "occurrences = ?, last_error = ?, last_run_at = ?, next_run_at = ? WHERE id = ?",
                (
                    occurrences,
                    "" if status == "ok" else detail,
                    moment,
                    nxt.timestamp() if nxt else None,
                    task_id,
                ),
            )
            conn.execute(
                "INSERT INTO scheduled_run_log (task_id, at, status, detail) VALUES (?, ?, ?, ?)",
                (task_id, moment, status, detail),
            )
        return self.get(task_id)

    def requeue_expired(self, *, now: float | None = None) -> int:
        """把租约过期还挂着 running 的任务放回队列；下次 claim 会重试（错过只补一次）。"""
        moment = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE scheduled_runs SET lease_until = NULL, running = 0 "
                "WHERE running = 1 AND lease_until IS NOT NULL AND lease_until < ?",
                (moment,),
            )
        return cursor.rowcount

    def logs(self, task_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM scheduled_run_log WHERE task_id = ? ORDER BY at DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]


def _utc(timestamp: float) -> Any:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(timestamp, tz=UTC)


def describe_task(task: dict[str, Any]) -> str:
    return describe(parse(task["rrule"]))
