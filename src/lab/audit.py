"""D 段：审计日志（谁在什么时候动了什么）。

## 为什么不是数据库表

项目已经有一个 Postgres，`usage_events` 就是那一层的东西。审计**不**放进去，
有三个具体理由，每条都能指到代码：

1. **`agent` 层现在完全不碰 DB**。`grep -rn "lab\\.db" src/lab/agent/` 是空的，
   `/v1/agent/chat` 的路由依赖只有 `require_token`（见 `agent_routes.py` 的
   `dependencies=[...]`）。审计要记的正是工具调用、审批、写文件 —— 全在 agent
   层里。放进 Postgres 就得让 agent 反向依赖 `lab.db`，或者让路由多一个
   `AsyncSession` 依赖，两者都会把现在已经理清的分层重新搅乱。

2. **`lab serve --no-db` 是文档里写明的模式**（纯聊天，不起 Postgres，
   见 `src/lab/app/serve.py`）。审计如果依赖 Postgres，这个模式下"谁读了文件"
   就完全不留痕迹 —— 而那个模式恰恰是威胁模型最需要审计的场合（没有业务库，
   能动的只有用户磁盘上的文件）。

3. **审计写入绝不能失败到影响主流程**。Postgres 连接断了、迁移没跑、连接池
   打满 —— 任何一种都不该让一次已经执行完的文件写入"报错"。SQLite 单文件
   写入没有连接池这一层，`INSERT` 的失败面小得多，而 `record()` 仍然把异常
   吞掉只记 warning（见该函数 docstring）。

## 为什么单独一个 SQLite 文件，不是往 `data/settings.json` 里堆

那个文件是**配置**（`workspace.WorkingDirectory`），语义是"当前值"，
整份读写、用户可手改。审计是**追加流**，只增不改，还会长到几十万行。
塞进配置文件的后果是：每次记一条审计都要重写整份配置，且用户手改配置时
会把审计历史一起覆盖掉。

## 写法和 `core/logging.py` 的关系

日志（`lab.api.access` 那些）是**运维视角**：按时间滚、会被轮转、
几分钟后最早的那批就没了，且默认只写 stdout。审计是**追责视角**：
必须能回答"上周三谁删了那个文件"，所以它得落盘、得能按动作/目标过滤、
得能长期保留。两者都留，因为它们的读者和保留期要求根本不同。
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

#: 审计动作的**闭集**。写成闭集而不是自由字符串，是因为它会被前端当过滤条件、
#: 也会被 `lab audit --action` 当参数：拼错一个字母就静默查不到东西，比报错糟糕。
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

#: 审计结局。`ok` / `denied` / `failed` 三态够回答"成没成"，
#: 而 `denied`（被策略或用户拒掉）与 `failed`（试了但出错）必须分开：
#: 前者是规则生效，后者是系统有问题，运维看这两个词的反应完全不同。
AuditOutcome = Literal["ok", "denied", "failed"]

OUTCOMES: Final[tuple[str, ...]] = ("ok", "denied", "failed")

#: 单条 `target` 的字符上限。文件路径可能很长，但审计表不是日志转储场：
#: 2000 字足够覆盖任何真实路径，超了就截断并留标记（不让一条病态输入撑爆库）。
MAX_TARGET_CHARS: Final[int] = 2000

#: 单条 `detail` 的字符上限。细节里放参数摘要与错误信息，同样不该无限长。
MAX_DETAIL_CHARS: Final[int] = 4000

#: 查询接口默认返回多少条、最多多少条。
DEFAULT_LIMIT: Final[int] = 50
MAX_LIMIT: Final[int] = 500

#: SQLite 忙等时长（秒）。多线程同时写时，等一会儿比立刻抛 `database is locked` 好。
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
    """审计库的位置。**函数不是常量**：测试靠 monkeypatch 它把文件指到 tmp_path。

    跟 `workspace.settings_path()` / `rag_settings.settings_path()` 是同一个约定，
    理由也一样：一个模块级常量会让"这一组测试共用真机上那份文件"变成默认行为。
    """
    return app_data_dir() / "audit.sqlite3"


@dataclass(frozen=True)
class AuditEvent:
    """一条审计记录。字段少而稳，因为它是**要被长期读**的数据。

    `at` 存 ISO-8601 且**带时区**（UTC）：本地时区存进去之后，换一台机器看
    同一份审计就会差几小时，而审计的第一性问题就是"什么时候"。
    """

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
    """截断到 `limit` 字并留一个明确的尾巴。

    不写"…"就只是短一点，读审计的人会以为是原文全部 —— 那种误解在追责场景里
    是有害的。所以截断必须可见。
    """
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _parse_data(raw: object) -> dict[str, Any]:
    """把 `data` 列解析回字典。坏 JSON / 非对象一律当成空。

    存储层的损坏不该让"查一条审计"整个失败：这条记录的
    `action`/`target`/`at` 才是主体，`data` 只是补充。
    """
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """开一个连接，保证建过表。调用方负责提交/回滚（用 `with conn:`）。

    `check_same_thread=False` + 每次调用现开现关：审计写入发生在
    `asyncio.to_thread` 的工作线程里（工具调用）和事件循环里（审批），
    两者不是同一个线程。连接对象不能跨线程共享，但**每次都新建**就绕开了
    这个问题，代价是每次多一次 `sqlite3.connect`（微秒级，且不常发生）。
    """
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, check_same_thread=False)
    try:
        # WAL：读写不互相阻塞。审计是"一边在写、一边可能有人查"的典型场景，
        # 默认的 rollback journal 会让查询把写入卡住。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        yield conn
    finally:
        conn.close()


#: 每写多少条顺手清一次过期行。与用量 / 余额保持同一个 200 的节奏：审计写入比
#: 用量稀（一次工具调用或审批一条），200 条在这里约等于「每几百次操作」。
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
    """记一条审计。**绝不抛异常**。

    为什么吞异常：审计的调用点全在"事情已经发生之后"（文件已写、代码已跑、
    审批已答复）。这时候抛出去只会让主流程报一个与真实原因无关的错，
    用户看到"保存失败"而其实保存成功了。审计写不进去是运维问题，
    记一条 warning 就够 —— 那正是日志该干的活，而不是让业务失败。

    这条也是"审计不能依赖 Postgres"的理由之一在代码里的落点：SQLite 这边
    失败面小，但依然要吞。
    """
    global _writes_since_cleanup

    try:
        payload = json.dumps(data or {}, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        # data 里有不可序列化的东西（例如 Path）。丢掉 data 但保住这一条记录：
        # "谁在什么时候干了什么" 比 "额外的结构化细节" 重要得多。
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

    不传时读配置 `AUDIT_RETENTION_DAYS`，**默认 0（不清理）**：审计此前没有任何
    清理逻辑，加这个能力不该顺手改变默认行为 —— 想清就显式给天数（例如 365）。
    和 `record` 一样，失败只记 warning、返回 0，绝不抛。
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

    `before_id` 是游标分页：审计会一直增长，`OFFSET` 越翻越慢，
    而"给我 id 小于 N 的下一批"在自增主键上是索引直查。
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
        # `instr` 而不是 `LIKE`：`LIKE` 里 `%` 和 `_` 是通配符，用户搜一个带下划线
        # 的文件名就会多命中一堆无关记录，且没有任何提示说"你的查询被当成了模式"。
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


#: 写入是一串短事务，但并发点有两个（工具线程 + 事件循环）。
#: 这个锁只保护"同一个进程里的写入不互相争 SQLite 的写锁"——
#: 不指望它跨进程，跨进程由 SQLite 自己的 `busy_timeout` 处理。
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
    """`record()` 的串行版本。并发写入时用它，避免频繁命中 `SQLITE_BUSY`。

    为什么不把锁放进 `record()` 里：`record()` 在事件循环线程上也会被调用，
    而锁是阻塞的 —— 万一 SQLite 卡住（磁盘满、NFS 上的家目录），
    事件循环会跟着停。工具调用那条路径本来就在工作线程里，用这把锁不怕；
    事件循环里那几处（审批）调用频率极低（人是秒级的），
    用 `record()` 直接写就够。

    签名与 `record()` 逐字对齐（不用 `**kwargs`）：转发签名会让 mypy 完全看不见
    参数，只能靠 `# type: ignore` 闭嘴 —— 而那条 ignore 早晚会变成一句谎话。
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
