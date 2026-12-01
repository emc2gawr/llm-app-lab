"""审计日志（谁在什么时候动了什么）：独立 SQLite 追加流，`record()` 绝不抛异常。

不放 Postgres：agent 层不碰 DB、`lab serve --no-db` 也要留痕；不写 settings.json：追加流不该整份重写。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

from lab.core.config import get_settings
from lab.core.logging import get_logger
from lab.paths import app_data_dir

logger = get_logger("lab.audit")

#: 动作闭集：会当前端过滤条件与 CLI 参数，拼错一个字母就静默查不到。
AuditAction = Literal[
    "tool.call",  # 一次工具调用（含被拒、超时、重复拦截）
    "approval.request",  # 弹了审批卡
    "approval.decide",  # 用户点了（批/拒/超时/取消）
    "config.change",  # 改了运行期设置（工作目录 / 模型提供方 / RAG / MCP）
    "document.change",  # 知识库入库或删除
    "sandbox.run",  # run_code 真的执行了一段代码
]

ACTIONS: Final[tuple[str, ...]] = (
    "tool.call",
    "approval.request",
    "approval.decide",
    "config.change",
    "document.change",
    "sandbox.run",
)

#: 审计结局；`denied`（规则生效）与 `failed`（系统出错）必须分开，运维看这两个词的反应不同。
AuditOutcome = Literal["ok", "denied", "failed"]

OUTCOMES: Final[tuple[str, ...]] = ("ok", "denied", "failed")

#: 单条 `target` 上限：路径可能很长，超了截断并留标记（不让病态输入撑爆库）。
MAX_TARGET_CHARS: Final[int] = 2000

#: 单条 `detail` 上限：细节里放参数摘要与错误信息，同样不该无限长。
MAX_DETAIL_CHARS: Final[int] = 4000

#: 查询接口默认返回多少条、最多多少条。
DEFAULT_LIMIT: Final[int] = 50
MAX_LIMIT: Final[int] = 500

#: SQLite 忙等时长（秒）：多线程同时写时，等一会儿比立刻抛 `database is locked` 好。
_BUSY_TIMEOUT_S: Final[float] = 5.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT    NOT NULL,
    action     TEXT    NOT NULL,
    outcome    TEXT    NOT NULL,
    target     TEXT    NOT NULL DEFAULT '',
    detail     TEXT    NOT NULL DEFAULT '',
    request_id TEXT    NOT NULL DEFAULT '',
    data       TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_audit_events_at ON audit_events (at);
CREATE INDEX IF NOT EXISTS ix_audit_events_action ON audit_events (action);
CREATE INDEX IF NOT EXISTS ix_audit_events_outcome ON audit_events (outcome);
"""


def database_path() -> Path:
    """审计库位置。**函数不是常量**：测试靠 monkeypatch 它把文件指到 tmp_path。"""
    return app_data_dir() / "audit.sqlite3"


@dataclass(frozen=True)
class AuditEvent:
    """一条审计记录。`at` 存 UTC ISO-8601（本地时区换机器看会差几小时）。"""

    at: str
    action: str
    outcome: str
    target: str = ""
    detail: str = ""
    request_id: str = ""
    id: int | None = None
    #: 结构化补充（`detail_json`），给程序读；`detail` 是给人读的一句话。
    data: dict[str, Any] = field(default_factory=dict)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "action": self.action,
            "outcome": self.outcome,
            "target": self.target,
            "detail": self.detail,
            "request_id": self.request_id,
            "data": self.data,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clip(value: str, limit: int) -> str:
    """截断到 `limit` 字并留一个可见的尾巴：不给标记，读审计的人会以为原文就这么短。"""
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _parse_data(raw: object) -> dict[str, Any]:
    """把 `data` 列解析回字典；坏 JSON / 非对象一律当空（存储损坏不该让整条审计查不出来）。"""
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """开一个连接，保证建过表；调用方负责提交/回滚（用 `with conn:`）。

    `check_same_thread=False` + 每次现开现关：写入来自工作线程与事件循环，连接不能跨线程共享。
    """
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, check_same_thread=False)
    try:
        # WAL：读写不互相阻塞（一边在写、一边可能有人查是常态）。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        yield conn
    finally:
        conn.close()


#: 每写多少条顺手清一次过期行。审计写入比用量稀，200 条约等于「每几百次操作」。
_CLEANUP_EVERY: Final[int] = 200

#: 进程内累计成功写入条数，只用于决定什么时候顺手清理。
_writes_since_cleanup = 0


def record(
    action: AuditAction,
    *,
    outcome: AuditOutcome,
    target: str = "",
    detail: str = "",
    request_id: str = "",
    data: dict[str, Any] | None = None,
) -> None:
    """记一条审计。**绝不抛异常**：调用点都在「事情已经发生之后」（文件已写、代码已跑），
    抛出去只会让主流程报一个与真实原因无关的错；写不进去是运维问题，记 warning 就够。
    """
    global _writes_since_cleanup

    try:
        payload = json.dumps(data or {}, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        # data 里有不可序列化的东西（例如 Path）：丢掉 data 但保住这一条记录。
        logger.warning("审计 data 无法序列化，已丢弃：%s", exc)
        payload = "{}"

    try:
        with _connect() as conn, conn:
            conn.execute(
                "INSERT INTO audit_events"
                " (at, action, outcome, target, detail, request_id, data)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    action,
                    outcome,
                    _clip(target, MAX_TARGET_CHARS),
                    _clip(detail, MAX_DETAIL_CHARS),
                    request_id,
                    _clip(payload, MAX_DETAIL_CHARS),
                ),
            )
    except Exception as exc:  # noqa: BLE001 - 审计失败绝不能影响业务
        logger.warning("审计写入失败（%s: %s），本条已丢弃", action, exc)
        return

    # 写成功才计数：失败的条数不该把「顺手清理」推快。
    _writes_since_cleanup += 1
    if _writes_since_cleanup % _CLEANUP_EVERY == 0:
        cleanup()


def cleanup(*, days: int | None = None) -> int:
    """删掉 `days` 天前的审计行，返回删除条数。`days <= 0` 表示不清理。

    不传时读 `AUDIT_RETENTION_DAYS`（**默认 0**：加这个能力不该顺手改变默认行为）。失败只记 warning、返回 0。
    """
    if days is None:
        days = get_settings().audit_retention_days
    if days <= 0:
        return 0
    cutoff = (
        (datetime.now(UTC) - timedelta(days=days))
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    try:
        with _connect() as conn, conn:
            cursor = conn.execute("DELETE FROM audit_events WHERE at < ?", (cutoff,))
            return int(cursor.rowcount or 0)
    except Exception as exc:  # noqa: BLE001 - 清理失败不能让业务失败
        logger.warning("审计清理失败：%s", exc)
        return 0


def query(
    *,
    action: str | None = None,
    outcome: str | None = None,
    target_contains: str | None = None,
    limit: int = DEFAULT_LIMIT,
    before_id: int | None = None,
) -> list[AuditEvent]:
    """按条件查审计，**最新的在前**。

    `before_id` 是游标分页：审计一直增长，OFFSET 越翻越慢，自增主键上「id 小于 N」是索引直查。
    """
    clauses: list[str] = []
    params: list[Any] = []
    if action:
        clauses.append("action = ?")
        params.append(action)
    if outcome:
        clauses.append("outcome = ?")
        params.append(outcome)
    if target_contains:
        # 用 `instr` 而不是 `LIKE`：`LIKE` 里 `%` 和 `_` 是通配符，搜带下划线的文件名会多命中。
        clauses.append("instr(target, ?) > 0")
        params.append(target_contains)
    if before_id is not None:
        clauses.append("id < ?")
        params.append(before_id)

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    capped = max(1, min(int(limit), MAX_LIMIT))
    sql = (
        "SELECT id, at, action, outcome, target, detail, request_id, data"
        f" FROM audit_events{where} ORDER BY id DESC LIMIT ?"
    )
    params.append(capped)

    try:
        with _connect() as conn:
            rows = conn.execute(sql, params).fetchall()
    except Exception as exc:  # noqa: BLE001 - 查询失败也只是"没查到"
        logger.warning("审计查询失败：%s", exc)
        return []
    return [
        AuditEvent(
            id=row[0],
            at=row[1],
            action=row[2],
            outcome=row[3],
            target=row[4],
            detail=row[5],
            request_id=row[6],
            data=_parse_data(row[7]),
        )
        for row in rows
    ]


def counts() -> dict[str, int]:
    """按动作分组的总数。界面上用来显示"各类操作各有多少条"。"""
    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT action, COUNT(*) FROM audit_events GROUP BY action"
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.warning("审计计数失败：%s", exc)
        return {}
    return {str(row[0]): int(row[1]) for row in rows}


#: 只保护「同进程内的写入不互相争 SQLite 写锁」，不跨进程（跨进程由 busy_timeout 处理）。
_write_lock = threading.Lock()


def record_safely(
    action: AuditAction,
    *,
    outcome: AuditOutcome,
    target: str = "",
    detail: str = "",
    request_id: str = "",
    data: dict[str, Any] | None = None,
) -> None:
    """`record()` 的串行版本：并发写入时用它，避免频繁命中 `SQLITE_BUSY`。

    锁不能放进 `record()`：事件循环线程上也会调用它，SQLite 卡住会连带停掉事件循环。
    签名与 `record()` 逐字对齐（不用 `**kwargs`，否则 mypy 看不见参数）。
    """
    with _write_lock:
        record(
            action,
            outcome=outcome,
            target=target,
            detail=detail,
            request_id=request_id,
            data=data,
        )


__all__ = [
    "cleanup",
    "ACTIONS",
    "DEFAULT_LIMIT",
    "MAX_DETAIL_CHARS",
    "MAX_LIMIT",
    "MAX_TARGET_CHARS",
    "OUTCOMES",
    "AuditAction",
    "AuditEvent",
    "AuditOutcome",
    "counts",
    "database_path",
    "query",
    "record",
    "record_safely",
]
