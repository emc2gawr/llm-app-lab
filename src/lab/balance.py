"""W13：余额快照 —— 每次模型调用前后各记一条「当时还剩多少钱」。

为什么落 sqlite 而不是继续放内存：

- `UsageLedger` 是进程内的，重启就清零，本来也只服务于「本次进程跑了多少」；
- 余额的用处恰恰是**跨重启看花了多少**，而且数据来自外部世界（中转站账单），
  我们自己算不出来，丢了就补不回来。

表 `balance_snapshots` 的三个关键设计：

1. `kind` 必须区分 `before` / `after`。差值 = after - before，一列混着放就配
   不上对；也顺手放得下 `manual`（设置页点「查询余额」）与 `window` 首尾。
2. `request_id` 允许为空。后台线程、脚本直调、流式断开都可能没有请求上下文，
   没有 id 的快照只能参与「窗口首尾差」，不能算单次花费 —— 界面必须把这两种
   精度分开显示，否则会给出一个看起来精确、其实混了别的请求的数。
3. 索引建在 `(provider_id, at)`：界面的查询永远是「某家 provider 最近 N 小时」。

写入照抄 `lab.audit`：每次新建连接（绕开 sqlite 的跨线程限制，代价微秒级）、
`WAL` + `synchronous=NORMAL`、异常吞掉只记 debug —— 记账失败不该让聊天失败。
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from lab.core.config import get_settings
from lab.paths import app_data_dir

logger = logging.getLogger(__name__)

#: 等写锁的时间。正常并发下是微秒级；给 5 秒是为了「另一个进程正在大片写入」时
#: 不要立刻抛 `database is locked`。
_BUSY_TIMEOUT_S: Final[float] = 5.0

_SCHEMA: Final[str] = """
CREATE TABLE IF NOT EXISTS balance_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL    NOT NULL,
    provider_id TEXT    NOT NULL,
    unit        TEXT    NOT NULL,
    kind        TEXT    NOT NULL,
    amount      REAL    NOT NULL,
    request_id  TEXT
);
CREATE INDEX IF NOT EXISTS idx_balance_provider_at
    ON balance_snapshots(provider_id, at);
CREATE INDEX IF NOT EXISTS idx_balance_request
    ON balance_snapshots(request_id);
"""

#: 进程内的写锁。sqlite 自己有文件锁，但 WAL 下「读旧页 + 升级写」仍可能拿到
#: `SQLITE_BUSY`；串行化本进程的写入几乎零成本，换来的是不丢采样点。
_write_lock = threading.Lock()

# 保留期与清理频率。表按请求数增长（一次调用两条），不清会一直涨；但每次都
# DELETE 等于让并发请求在写锁上排队，所以攒够一批再清。
RETENTION_DAYS = 30.0
_PRUNE_EVERY = 200
_writes_since_prune = 0


def database_path() -> Path:
    """`data/balance.sqlite3`。和 `audit.sqlite3` 一样是运行期产物（.gitignore）。"""
    return app_data_dir() / "balance.sqlite3"


@contextlib.contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        # 每个连接都设一遍：WAL 是持久属性，但 synchronous 是连接级的。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        yield conn
    finally:
        conn.close()


def record(
    provider_id: str,
    *,
    unit: str,
    kind: str,
    amount: float,
    request_id: str | None = None,
    at: float | None = None,
) -> None:
    """写一条快照；出错直接抛（测试与脚本用）。业务路径请用 `record_safely`。"""
    stamp = time.time() if at is None else at
    with _write_lock, _connect() as conn:
        conn.execute(
            "INSERT INTO balance_snapshots (at, provider_id, unit, kind, amount, request_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (stamp, provider_id, unit, kind, float(amount), request_id),
        )
        conn.commit()


def record_safely(
    provider_id: str,
    *,
    unit: str,
    kind: str,
    amount: float,
    request_id: str | None = None,
    at: float | None = None,
) -> bool:
    """记一条快照，**永不抛**。返回是否真的写进去了（调用方一般不关心）。"""
    try:
        record(
            provider_id,
            unit=unit,
            kind=kind,
            amount=amount,
            request_id=request_id,
            at=at,
        )
    except (sqlite3.Error, OSError) as exc:
        # 只记 debug：磁盘满、权限不对、数据目录被换成文件时，每轮工具调用都会
        # 走到这里，警告会刷屏。OSError 也要接：`_connect` 里的 mkdir 在建不了
        # 目录时抛的是它，不是 sqlite3.Error。
        logger.debug("写余额快照失败: %s", exc)
        return False
    _maybe_prune()
    return True


def _maybe_prune() -> None:
    """每 `_PRUNE_EVERY` 次成功写入清一次过期快照。永不抛。"""
    global _writes_since_prune
    _writes_since_prune += 1
    if _writes_since_prune < _PRUNE_EVERY:
        return
    _writes_since_prune = 0
    try:
        prune(older_than_days=float(get_settings().balance_retention_days))
    except (sqlite3.Error, OSError) as exc:
        logger.debug("清理余额快照失败: %s", exc)


def recent(*, provider_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """最近 N 条快照（新→旧）。"""
    sql = "SELECT * FROM balance_snapshots"
    params: list[Any] = []
    if provider_id is not None:
        sql += " WHERE provider_id = ?"
        params.append(provider_id)
    sql += " ORDER BY at DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def latest(provider_id: str) -> dict[str, Any] | None:
    """这家 provider 的最后一次读数（任何 kind）。"""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM balance_snapshots WHERE provider_id = ? ORDER BY at DESC LIMIT 1",
            (provider_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def window(provider_id: str, *, since: float) -> dict[str, Any]:
    """`since` 之后的首尾读数 → 这段时间花了多少。

    首尾差是**同一条时间线上**的两个点，天然把并发请求合计进去，所以它比
    「每次请求各自算 after - before 再相加」准。代价是：窗口内充值会让差值
    变小甚至变负，因此返回 `recharged` 让界面能说「窗口内充值过，差值不作数」。
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT at, amount, unit, kind FROM balance_snapshots"
            " WHERE provider_id = ? AND at >= ? ORDER BY at ASC",
            (provider_id, since),
        ).fetchall()
    if not rows:
        return {"first": None, "last": None, "spent": None, "samples": 0, "recharged": False}
    first = dict(rows[0])
    last = dict(rows[-1])
    spent = first["amount"] - last["amount"]
    return {
        "first": first["amount"],
        "last": last["amount"],
        "spent": round(spent, 8),
        # 采样数只数请求自动留下的读数：手动点一次「余额」也是一次真实读数
        # （所以首尾差要用它），但它不代表又发生了一次调用，数进去会让人误判流量。
        "samples": sum(1 for row in rows if row["kind"] != "manual"),
        "recharged": spent < 0,
    }


def paired(*, limit: int = 20) -> list[dict[str, Any]]:
    """把同一 `request_id` 的 before / after 配成对，算单次花费（近似）。

    为什么标「近似」：两个请求并发时，A 的 before 和 B 的 before 是同一个余额，
    A 的 after 已经包含了 B 的一部分消耗。举例（余额 100）：A 与自己算 10、
    B 算 20，合计 30，而实际只花了 20。所以界面把单次值写成 `≈`，并在
    「窗口首尾差」旁边给出更可信的那个数。
    """
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT b.request_id AS request_id,
                   b.provider_id AS provider_id,
                   b.unit       AS unit,
                   b.amount     AS before_amount,
                   a.amount     AS after_amount,
                   a.at         AS at
              FROM balance_snapshots AS b
              JOIN balance_snapshots AS a
                ON a.request_id = b.request_id
               AND a.provider_id = b.provider_id
               AND a.kind = 'after'
               AND b.kind = 'before'
             WHERE b.request_id IS NOT NULL
             ORDER BY a.at DESC
             LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [
        {
            "request_id": row["request_id"],
            "provider_id": row["provider_id"],
            "unit": row["unit"],
            "spent": round(row["before_amount"] - row["after_amount"], 8),
            "at": row["at"],
            "approximate": True,
        }
        for row in rows
    ]


def prune(*, older_than_days: float | None = None) -> int:
    """删掉太老的快照，返回删除条数。被 `record_safely` 每 200 次调用一次。

    `older_than_days` 不给时读配置 `BALANCE_RETENTION_DAYS`（默认 30 天）；
    `<= 0` 表示不清理，直接返回 0。
    """
    if older_than_days is None:
        older_than_days = float(get_settings().balance_retention_days)
    if older_than_days <= 0:
        return 0
    cutoff = time.time() - older_than_days * 86400
    with _write_lock, _connect() as conn:
        cursor = conn.execute("DELETE FROM balance_snapshots WHERE at < ?", (cutoff,))
        conn.commit()
        return int(cursor.rowcount or 0)


def reset() -> None:
    """清空表；测试用。"""
    global _writes_since_prune
    _writes_since_prune = 0
    with _write_lock, _connect() as conn:
        conn.execute("DELETE FROM balance_snapshots")
        conn.commit()


__all__ = [
    "RETENTION_DAYS",
    "database_path",
    "latest",
    "paired",
    "prune",
    "record",
    "record_safely",
    "recent",
    "reset",
    "window",
]
