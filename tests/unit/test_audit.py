"""`lab.audit` 的单元测试。

三条主线：
1. **写进去就一定能读出来** —— 审计最怕的不是写错格式，是"以为记下了其实没落盘"。
2. **筛选是真的筛选** —— `target_contains` 用 `instr` 而不是 `LIKE`，这条必须有
   测试钉住：`%` 和 `_` 在 `LIKE` 里是通配符，用户搜带下划线的文件名会静默多命中。
3. **record 绝不抛异常** —— 它的调用点全在"事情已经发生之后"，抛出去只会让主
   流程报一个与真实原因无关的错。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lab import audit


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个用例一份干净的库。

    `database_path` 是**函数**不是常量（沿用 `workspace.settings_path()` 的约定），
    所以这里能直接 monkeypatch。
    """
    db = tmp_path / "audit.sqlite3"
    monkeypatch.setattr(audit, "database_path", lambda: db)
    return db


# --------------------------------------------------------------- 基本读写


def test_record_then_query_round_trips(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok", target="write_file: notes.md", detail="已写入")
    events = audit.query()

    assert len(events) == 1
    event = events[0]
    assert event.action == "tool.call"
    assert event.outcome == "ok"
    assert event.target == "write_file: notes.md"
    assert event.detail == "已写入"
    assert event.id == 1


def test_query_returns_newest_first(isolated: Path) -> None:
    for index in range(3):
        audit.record("tool.call", outcome="ok", target=f"t{index}")

    assert [event.target for event in audit.query()] == ["t2", "t1", "t0"]


def test_data_actually_reaches_the_database(isolated: Path) -> None:
    """`data` 曾经在 `record()` 里被序列化完直接丢掉（`_ = payload`）。

    那种代码比没有更糟：读代码的人会以为 JSON 存下来了，直到某一天需要它。
    """
    audit.record("sandbox.run", outcome="ok", data={"exit_code": 0, "net": False})

    with sqlite3.connect(isolated) as conn:
        rows = conn.execute("SELECT data FROM audit_events").fetchall()

    # 紧凑分隔符（）是刻意的：审计表只增，每个字符
    # 都要在磁盘上留很久，空格属于可省的体积。
    assert rows == [('{"exit_code":0,"net":false}',)]


def test_data_survives_round_trip(isolated: Path) -> None:
    audit.record("sandbox.run", outcome="ok", data={"exit_code": 0, "tags": ["a"]})

    assert audit.query()[0].data == {"exit_code": 0, "tags": ["a"]}


def test_defaults_are_empty_strings(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok")

    event = audit.query()[0]
    assert event.target == ""
    assert event.detail == ""
    assert event.request_id == ""
    assert event.data == {}


# --------------------------------------------------------------- 筛选


def test_filter_by_action(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok", target="a")
    audit.record("approval.decide", outcome="ok", target="b")

    assert [event.target for event in audit.query(action="tool.call")] == ["a"]


def test_filter_by_outcome(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok", target="a")
    audit.record("tool.call", outcome="denied", target="b")
    audit.record("tool.call", outcome="failed", target="c")

    assert [event.target for event in audit.query(outcome="denied")] == ["b"]


def test_target_contains_is_a_substring_not_a_pattern(isolated: Path) -> None:
    """`%` 和 `_` 在 `LIKE` 里是通配符 —— 用 `instr` 才不会被当成模式。

    这条测试就是给那次改写留下的证据：如果哪天有人"顺手"改回 `LIKE`，
    `query(target_contains="%")` 会突然返回全部记录，这里会红。
    """
    audit.record("tool.call", outcome="ok", target="my_file.md")
    audit.record("tool.call", outcome="ok", target="myXfile.md")

    assert [event.target for event in audit.query(target_contains="_")] == ["my_file.md"]
    assert [event.target for event in audit.query(target_contains="_file")] == ["my_file.md"]
    assert audit.query(target_contains="%") == []


def test_filters_combine(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok", target="keep")
    audit.record("tool.call", outcome="denied", target="keep")
    audit.record("tool.call", outcome="denied", target="drop")

    found = audit.query(action="tool.call", outcome="denied", target_contains="keep")
    assert [event.target for event in found] == ["keep"]


def test_before_id_pages_backwards(isolated: Path) -> None:
    for index in range(5):
        audit.record("tool.call", outcome="ok", target=f"t{index}")

    first = audit.query(limit=2)
    assert [event.target for event in first] == ["t4", "t3"]

    second = audit.query(limit=2, before_id=first[-1].id)
    assert [event.target for event in second] == ["t2", "t1"]


# --------------------------------------------------------------- 边界


def test_limit_zero_still_returns_one(isolated: Path) -> None:
    """`limit=0` 不能返回空 —— 一个"查到了"的请求得到 0 条，调用方分不清
    「没有记录」和「参数写错了」。"""
    audit.record("tool.call", outcome="ok", target="a")
    audit.record("tool.call", outcome="ok", target="b")

    assert len(audit.query(limit=0)) == 1


def test_limit_above_max_is_capped(isolated: Path) -> None:
    for index in range(audit.MAX_LIMIT + 10):
        audit.record("tool.call", outcome="ok", target=f"t{index}")

    assert len(audit.query(limit=10_000)) == audit.MAX_LIMIT


def test_long_target_and_detail_are_clipped(isolated: Path) -> None:
    audit.record(
        "tool.call",
        outcome="ok",
        target="x" * (audit.MAX_TARGET_CHARS + 500),
        detail="y" * (audit.MAX_DETAIL_CHARS + 500),
    )

    event = audit.query()[0]
    assert len(event.target) == audit.MAX_TARGET_CHARS
    assert len(event.detail) == audit.MAX_DETAIL_CHARS
    assert event.target.endswith("…")
    assert event.detail.endswith("…")


def test_broken_data_column_reads_as_empty_dict(isolated: Path) -> None:
    """库可能是旧版本写的、也可能被人手改过 —— 坏 JSON 不能让查询整个崩。"""
    audit.record("tool.call", outcome="ok", target="a")
    with sqlite3.connect(isolated) as conn:
        conn.execute("UPDATE audit_events SET data = 'not json'")
        conn.commit()

    assert audit.query()[0].data == {}


def test_data_that_cannot_serialize_still_records_the_event(isolated: Path) -> None:
    """丢 `data` 还是丢整条记录？丢 data —— 审计的正文是"发生了什么"。"""

    class Unserializable:
        def __repr__(self) -> str:  # pragma: no cover - 只为可读性
            return "<nope>"

    audit.record("tool.call", outcome="ok", target="kept", data={"bad": Unserializable()})

    events = audit.query()
    assert len(events) == 1
    assert events[0].target == "kept"


# --------------------------------------------------------------- 不抛异常


def test_record_never_raises_when_the_disk_is_gone(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """审计写不进去，主流程也照走 —— 调用点全在"事情已经发生之后"。"""
    monkeypatch.setattr(
        audit, "database_path", lambda: tmp_path / "nope" / "deep" / "audit.sqlite3"
    )
    # 父目录会被 mkdir(parents=True) 建出来，所以这条路其实能成；
    # 把它指到一个不可写的文件上去才真的会失败。
    blocked = tmp_path / "blocked"
    blocked.write_text("我是文件，不是目录", encoding="utf-8")
    monkeypatch.setattr(audit, "database_path", lambda: blocked / "audit.sqlite3")

    audit.record("tool.call", outcome="ok", target="什么都不该发生")


def test_record_safely_is_serializable(isolated: Path) -> None:
    """`record_safely` 存在的理由就是给线程池用；串行写两条不能互相丢。"""
    audit.record_safely(action="tool.call", outcome="ok", target="a")
    audit.record_safely(action="tool.call", outcome="ok", target="b")

    assert [event.target for event in audit.query()] == ["b", "a"]


# --------------------------------------------------------------- 计数


def test_counts_groups_by_action(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok")
    audit.record("tool.call", outcome="ok")
    audit.record("approval.decide", outcome="denied")

    assert audit.counts() == {"tool.call": 2, "approval.decide": 1}


def test_counts_on_empty_database(isolated: Path) -> None:
    assert audit.counts() == {}


# --------------------------------------------------------------- 闭集


def test_actions_and_outcomes_are_the_expected_closed_sets() -> None:
    """这两个元组会被 CLI 的 `choices` 和前端筛选框消费。

    加动作就要同步改两处；写成断言是为了让"加一个忘记另一处"当场红。
    """
    assert audit.ACTIONS == (
        "tool.call",
        "approval.request",
        "approval.decide",
        "config.change",
        "document.change",
        "sandbox.run",
    )
    assert audit.OUTCOMES == ("ok", "denied", "failed")


def test_event_to_public_maps_every_field(isolated: Path) -> None:
    audit.record(
        "config.change",
        outcome="ok",
        target="working-directory",
        detail="设成了 /tmp",
        request_id="req-abc",
        data={"path": "/tmp"},
    )

    public = audit.query()[0].to_public()
    assert public == {
        "id": 1,
        "at": public["at"],
        "action": "config.change",
        "outcome": "ok",
        "target": "working-directory",
        "detail": "设成了 /tmp",
        "request_id": "req-abc",
        "data": {"path": "/tmp"},
    }


def test_timestamps_are_utc_iso_8601(isolated: Path) -> None:
    """存的永远是 UTC：跨机器读同一份审计才不会差几小时。"""
    audit.record("tool.call", outcome="ok")

    at = audit.query()[0].at
    assert at.endswith("Z")
    assert "T" in at
    assert len(at) == len("2026-11-27T14:35:22Z")


def test_database_path_lives_under_the_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """恢复到真实实现上验一次：文件名与位置都要对。"""
    monkeypatch.setattr("lab.audit.app_data_dir", lambda: tmp_path)

    assert audit.database_path() == tmp_path / "audit.sqlite3"


def test_schema_is_reentrant(isolated: Path) -> None:
    """表已存在时再连一次不能炸（每次 record 都会 executescript）。"""
    audit.record("tool.call", outcome="ok")
    audit.record("tool.call", outcome="ok")

    assert len(audit.query()) == 2


# --------------------------------------------------------------- 保留期清理


def _age_row(db: Path, target: str, at: str) -> None:
    """把某条审计的 `at` 改成指定时间（模拟「很久以前」）。"""
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE audit_events SET at = ? WHERE target = ?", (at, target))


def test_cleanup_removes_rows_older_than_retention(isolated: Path) -> None:
    audit.record("tool.call", outcome="ok", target="old")
    audit.record("tool.call", outcome="ok", target="fresh")
    _age_row(isolated, "old", "2000-01-01T00:00:00Z")

    assert audit.cleanup(days=30) == 1
    assert [event.target for event in audit.query()] == ["fresh"]


def test_cleanup_is_off_by_default(isolated: Path) -> None:
    """默认 0 = 不清理 —— 审计此前没有清理逻辑，这里不顺手改变默认行为。"""
    audit.record("tool.call", outcome="ok", target="old")
    _age_row(isolated, "old", "2000-01-01T00:00:00Z")

    assert audit.cleanup() == 0
    assert audit.cleanup(days=0) == 0
    assert len(audit.query()) == 1


def test_record_triggers_cleanup_every_n_writes(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, object]] = []

    def spy_cleanup(**kwargs: object) -> int:
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(audit, "_CLEANUP_EVERY", 2)
    monkeypatch.setattr(audit, "_writes_since_cleanup", 0)
    monkeypatch.setattr(audit, "cleanup", spy_cleanup)

    audit.record("tool.call", outcome="ok", target="a")
    assert calls == []
    audit.record("tool.call", outcome="ok", target="b")
    assert calls == [{}]
    audit.record("tool.call", outcome="ok", target="c")
    assert calls == [{}]
