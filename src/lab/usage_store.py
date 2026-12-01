"""用量历史落盘：每次成功调用一行，只增不改，重启不丢（SQLite）。

写入绝不抛异常；保留期默认 30 天（`USAGE_RETENTION_DAYS`），清理随写入顺手做（每 200 条一次）。
"""

from __future__ import annotations

import itertools
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol

from lab.core.config import get_settings
from lab.core.logging import get_logger
from lab.paths import app_data_dir

logger = get_logger("lab.usage")

#: 历史保留天数；改它只影响以后写入时的清理。
RETENTION_DAYS: Final[int] = 30

#: 查询默认条数与上限；上限 200 因为一行更宽、界面一页最多展示 100 条。
DEFAULT_LIMIT: Final[int] = 50
MAX_LIMIT: Final[int] = 200

#: SQLite 忙等（秒）。写入点只有一个（`UsageLedger.record`），但读可能同时在跑。
_BUSY_TIMEOUT_S: Final[float] = 5.0

#: 每写多少条顺手清一次过期行。
_CLEANUP_EVERY: Final[int] = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                TEXT    NOT NULL,
    created_at        REAL    NOT NULL,
    request_id        TEXT    NOT NULL DEFAULT '',
    route             TEXT    NOT NULL DEFAULT '',
    model             TEXT    NOT NULL DEFAULT '',
    provider          TEXT    NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    total_tokens      INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL    NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    cost_source       TEXT    NOT NULL DEFAULT 'none'
);
CREATE INDEX IF NOT EXISTS ix_usage_events_created  ON usage_events (created_at);
CREATE INDEX IF NOT EXISTS ix_usage_events_model    ON usage_events (model);
CREATE INDEX IF NOT EXISTS ix_usage_events_provider ON usage_events (provider);
CREATE INDEX IF NOT EXISTS ix_usage_events_route    ON usage_events (route);
"""


class _RecordLike(Protocol):
    """结构化入参：只要这几个字段。用 Protocol 而不是 import `core.usage`，避免循环依赖。"""

    @property
    def request_id(self) -> str | None: ...

    @property
    def route(self) -> str: ...

    @property
    def model(self) -> str: ...

    @property
    def provider(self) -> str: ...

    @property
    def prompt_tokens(self) -> int: ...

    @property
    def completion_tokens(self) -> int: ...

    @property
    def cached_tokens(self) -> int: ...

    @property
    def cost_usd(self) -> float: ...

    @property
    def latency_ms(self) -> int: ...

    @property
    def created_at(self) -> float: ...


@dataclass(frozen=True)
class UsageEvent:
    """一条历史调用；字段与 `core.usage.UsageRecord` 对齐，另加 `id` 与 `at`（UTC ISO-8601）。"""

    at: str
    created_at: float
    route: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    total_tokens: int
    cost_usd: float
    latency_ms: int
    cost_source: str = "none"
    request_id: str = ""
    id: int | None = None

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "created_at": self.created_at,
            "request_id": self.request_id,
            "route": self.route,
            "model": self.model,
            "provider": self.provider,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
            "cost_source": self.cost_source,
        }


def database_path() -> Path:
    """历史库位置；**函数不是常量**，测试靠 monkeypatch 它指到 tmp_path。"""
    return app_data_dir() / "usage.sqlite3"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """每次现开现关：写入来自事件循环，读来自请求线程，连接不能跨线程共享。"""
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, check_same_thread=False)
    try:
        # WAL：一边写一边查是这张表的常态（有人在看日志页时仍在聊天）。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        yield conn
    finally:
        conn.close()


def _iso(created_at: float) -> str:
    return (
        datetime.fromtimestamp(created_at, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


#: 写入计数，用来决定什么时候顺手清理过期行。
_write_counter = itertools.count(1)
#: 只保护"同进程内别同时写 SQLite"，不跨进程（跨进程由 busy_timeout 处理）。
_write_lock = threading.Lock()


def record(entry: _RecordLike) -> None:
    """落一行历史。**绝不抛异常**（理由见模块头）。"""
    try:
        with _write_lock, _connect() as conn, conn:
            conn.execute(
                "INSERT INTO usage_events ("
                " at, created_at, request_id, route, model, provider,"
                " prompt_tokens, completion_tokens, cached_tokens, total_tokens,"
                " cost_usd, latency_ms, cost_source"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _iso(entry.created_at),
                    float(entry.created_at),
                    entry.request_id or "",
                    entry.route,
                    entry.model,
                    entry.provider,
                    int(entry.prompt_tokens),
                    int(entry.completion_tokens),
                    int(entry.cached_tokens),
                    int(entry.prompt_tokens) + int(entry.completion_tokens),
                    float(entry.cost_usd),
                    int(entry.latency_ms),
                    "price_table" if entry.cost_usd > 0 else "none",
                ),
            )
    except Exception as exc:  # noqa: BLE001 - 历史写不进去不能让聊天失败
        logger.warning("用量历史写入失败（%s），本条已丢弃：%s", entry.route, exc)
        return

    if next(_write_counter) % _CLEANUP_EVERY == 0:
        cleanup()


def query(
    *,
    route: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    since: float | None = None,
    until: float | None = None,
    limit: int = DEFAULT_LIMIT,
    before_id: int | None = None,
) -> list[UsageEvent]:
    """按条件查历史，**最新的在前**；`before_id` 是游标分页。

    筛选一律等值/范围（不做 LIKE 模式匹配）：`model` 里的 `_` `/` `.` 在 LIKE 里全是陷阱。
    """
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (("route", route), ("model", model), ("provider", provider)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("created_at <= ?")
        params.append(float(until))
    if before_id is not None:
        clauses.append("id < ?")
        params.append(int(before_id))

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    capped = max(1, min(int(limit), MAX_LIMIT))
    sql = (
        "SELECT id, at, created_at, request_id, route, model, provider,"
        " prompt_tokens, completion_tokens, cached_tokens, total_tokens,"
        " cost_usd, latency_ms, cost_source"
        f" FROM usage_events{where} ORDER BY id DESC LIMIT ?"
    )
    params.append(capped)

    try:
        with _connect() as conn:
            rows = conn.execute(sql, params).fetchall()
    except Exception as exc:  # noqa: BLE001 - 查不到就是"没有历史"，不是错误
        logger.warning("用量历史查询失败：%s", exc)
        return []
    return [
        UsageEvent(
            id=row[0],
            at=row[1],
            created_at=row[2],
            request_id=row[3],
            route=row[4],
            model=row[5],
            provider=row[6],
            prompt_tokens=row[7],
            completion_tokens=row[8],
            cached_tokens=row[9],
            total_tokens=row[10],
            cost_usd=row[11],
            latency_ms=row[12],
            cost_source=row[13],
        )
        for row in rows
    ]


def total(
    *,
    route: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    since: float | None = None,
    until: float | None = None,
) -> int:
    """历史条数（分页上的「总计」），筛选条件必须与 `query()` 一致。

    两处按不同条件算，用户会看到「总计 5 条，但这一页只有 2 条且没有下一页」这种自相矛盾。失败按 0。
    """
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (("route", route), ("model", model), ("provider", provider)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("created_at <= ?")
        params.append(float(until))

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        with _connect() as conn:
            return int(
                conn.execute(f"SELECT COUNT(*) FROM usage_events{where}", params).fetchone()[0]
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("用量历史计数失败：%s", exc)
        return 0


def cleanup(*, days: int | None = None) -> int:
    """删掉超过保留期的行，返回删除条数；`days <= 0` 表示不清理。失败按 0 处理，不抛。

    不传 `days` 时读 `USAGE_RETENTION_DAYS`（默认 30 天，与旧常量一致）；Settings 是 lru_cache 的，改 `.env` 仍需重启。
    """
    if days is None:
        days = get_settings().usage_retention_days
    if days <= 0:
        return 0
    cutoff = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    try:
        with _connect() as conn, conn:
            cursor = conn.execute("DELETE FROM usage_events WHERE created_at < ?", (cutoff,))
            return int(cursor.rowcount or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("用量历史清理失败：%s", exc)
        return 0


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "RETENTION_DAYS",
    "UsageEvent",
    "cleanup",
    "database_path",
    "query",
    "record",
    "total",
]
