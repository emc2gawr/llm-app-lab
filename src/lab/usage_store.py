"""用量历史落盘（D1）：每一次成功调用都留一行，重启不丢。

## 为什么要有它

`lab.core.usage.UsageLedger` 是**进程内**账本：deque 上限 1000 条、进程一退就
归零。它回答的是"这个进程现在干了多少活"，适合仪表盘；但"上周三那次超时是
哪家渠道"这类问题它答不了 —— 重启一次，历史就没了。管理台的日志页要的正是
后者，所以这里再加一层只增不改的落盘。

## 为什么是 SQLite，不是 Postgres

和 `lab.audit` 同一个理由（那个模块的文件头写了三条），这里只说新增的一条：
用量历史是**高频写、低频读**的追加流。Postgres 连接池 + 迁移那一套对
"每来一次模型调用就写一行"来说太重，而 SQLite 单文件写入没有连接池这一层。
代价是并发写要靠 `busy_timeout` 顶着，所以下面用了和审计一样的
"每次新连接 + WAL + NORMAL 同步"。

## 为什么写入绝不抛异常

调用点在 `UsageLedger.record()` 里，也就是"上游已经答完、账已经算完"之后。
这时候抛出去，用户看到的是"聊天失败"，而其实聊天成功了 —— 和审计那边
完全一样的坑。

## 保留期

30 天（`RETENTION_DAYS`）。清理**随写入顺手做**（每 200 条一次），不再单独
起定时任务：一次 DELETE 走 `created_at` 索引，成本远低于一个常驻线程，
而且"写的时候顺便删旧的"不会漏。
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

#: 历史保留天数。改它只影响**以后**写入时的清理，已经超期的行下一次写入就会被删。
RETENTION_DAYS: Final[int] = 30

#: 查询默认条数与上限。上限压得比审计低（500 → 200），因为这里一行更宽、
#: 界面一页最多也就展示 100 条，再多只是浪费带宽。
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
    """结构化的入参：只要这几个字段。

    用 `Protocol` 而不是 import `core.usage.UsageRecord`，是因为 `core.usage`
    要 import 本模块（记账时顺手落盘），反过来 import 就成环了。
    """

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
    """一条历史调用。字段与 `core.usage.UsageRecord` 对齐，另加 `id` 与 `at`。

    `at` 存 UTC ISO-8601（和审计一致）：本地时区存进去，换台机器看同一份
    历史就会差几小时，而"什么时候"正是这张表第一重要的事。
    """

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
    """历史库位置。**函数不是常量**：测试靠 monkeypatch 它指到 tmp_path。

    与 `audit.database_path()` / `workspace.settings_path()` 同一个约定。
    """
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
    """按条件查历史，**最新的在前**。

    `before_id` 是游标分页：这张表只增不减，`OFFSET` 越翻越慢，而
    "给我 id 小于 N 的下一批"在自增主键上是索引直查。
    筛选一律用等值/范围（不做 `LIKE` 模式匹配）：`model` 里的 `_` `/` `.`
    在 `LIKE` 里全是陷阱，而这几列本来就是有限枚举。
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
    """历史条数（分页上的"总计"）。筛选条件与 `query()` 保持一致。

    必须是同一套 WHERE：分页上「总计 N」与「这一页」如果按不同条件算，
    用户会看到「总计 5 条，但筛选后一页只有 2 条且没有下一页」这种自相矛盾。
    查询失败按 0 处理，不抛。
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
    """删掉超过保留期的行，返回删除条数。`days <= 0` 表示不清理。失败按 0 处理，不抛。

    不传 `days` 时读配置 `USAGE_RETENTION_DAYS`（默认 30 天 —— 和写死常量时一致，
    所以升级本身不改变行为）。改配置不需要重启进程的话术在这里不成立：这个值在
    **每次写入顺手清理时**才被读，Settings 是 lru_cache 的，改 `.env` 仍需重启。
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
