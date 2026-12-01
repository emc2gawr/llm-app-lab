"""W13：余额快照的 sqlite 存储。

三件事必须钉住：

1. `before` / `after` 的语义 —— 差值方向反了，界面会显示「花了负数」；
2. 窗口首尾差 —— 它比逐请求相加准（并发请求会互相污染），充值时会变负，
   所以要有 `recharged` 标记而不是硬掰成 0；
3. 写失败必须静默 —— 记账挂了不能让聊天挂掉。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from lab import balance as bal
from lab.core.config import get_settings


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """每个用例一个独立的 sqlite 文件；不碰仓库里的 `data/`。"""
    target = tmp_path / "data" / "balance.sqlite3"
    monkeypatch.setattr(bal, "database_path", lambda: target)
    yield target


def test_record_then_latest_and_recent(db: Path) -> None:
    bal.record("acme", unit="usd", kind="before", amount=100.0, at=1.0)
    bal.record("acme", unit="usd", kind="after", amount=90.0, at=2.0)
    bal.record("beta", unit="cny", kind="manual", amount=7.5, at=3.0)

    latest = bal.latest("acme")
    assert latest is not None
    assert latest["kind"] == "after"
    assert latest["amount"] == pytest.approx(90.0)

    rows = bal.recent(provider_id="acme")
    assert [row["kind"] for row in rows] == ["after", "before"]
    assert len(bal.recent()) == 3


def test_recent_ignores_other_providers_and_honours_limit(db: Path) -> None:
    for index in range(5):
        bal.record("acme", unit="usd", kind="manual", amount=float(index), at=float(index))
    bal.record("beta", unit="usd", kind="manual", amount=1.0, at=99.0)

    assert [row["amount"] for row in bal.recent(provider_id="acme", limit=2)] == [4.0, 3.0]


def test_window_spent_is_first_minus_last(db: Path) -> None:
    bal.record("acme", unit="usd", kind="before", amount=100.0, at=1.0)
    bal.record("acme", unit="usd", kind="before", amount=95.0, at=2.0)
    bal.record("acme", unit="usd", kind="after", amount=80.0, at=3.0)

    spend = bal.window("acme", since=0.0)
    assert spend["samples"] == 3
    assert spend["first"] == pytest.approx(100.0)
    assert spend["last"] == pytest.approx(80.0)
    assert spend["spent"] == pytest.approx(20.0)
    assert spend["recharged"] is False


def test_window_samples_ignore_manual_readings(db: Path) -> None:
    """手动点一次「余额」是真实读数（首尾差要用它），但不是一次调用，
    数进采样会让人以为这段时间又跑了三次请求。"""
    bal.record("acme", unit="usd", kind="manual", amount=100.0, at=1.0)
    bal.record("acme", unit="usd", kind="before", amount=99.0, at=2.0)
    bal.record("acme", unit="usd", kind="after", amount=98.0, at=3.0)

    spend = bal.window("acme", since=0.0)
    assert spend["samples"] == 2
    assert spend["first"] == pytest.approx(100.0)
    assert spend["spent"] == pytest.approx(2.0)


def test_window_flags_a_top_up_instead_of_reporting_negative_spend(db: Path) -> None:
    """窗口内充值 → 首尾差变负。把负数硬掰成 0 会让「花了多少」看起来正常，
    但其实那段时间的数字全都不可用，界面要靠这个标记说人话。"""
    bal.record("acme", unit="usd", kind="manual", amount=5.0, at=1.0)
    bal.record("acme", unit="usd", kind="manual", amount=105.0, at=2.0)

    spend = bal.window("acme", since=0.0)
    assert spend["spent"] == pytest.approx(-100.0)
    assert spend["recharged"] is True


def test_window_outside_the_range_is_empty(db: Path) -> None:
    bal.record("acme", unit="usd", kind="manual", amount=1.0, at=1.0)
    spend = bal.window("acme", since=100.0)
    assert spend == {
        "first": None,
        "last": None,
        "spent": None,
        "samples": 0,
        "recharged": False,
    }


def test_paired_joins_before_and_after_by_request_id(db: Path) -> None:
    bal.record("acme", unit="usd", kind="before", amount=100.0, request_id="req-1", at=1.0)
    bal.record("acme", unit="usd", kind="after", amount=90.0, request_id="req-1", at=2.0)
    # 只有 before 的请求不配对（客户端中途断开，after 还没写）。
    bal.record("acme", unit="usd", kind="before", amount=90.0, request_id="req-2", at=3.0)

    pairs = bal.paired(limit=10)
    assert len(pairs) == 1
    assert pairs[0]["request_id"] == "req-1"
    assert pairs[0]["spent"] == pytest.approx(10.0)
    assert pairs[0]["approximate"] is True


def test_paired_requires_the_same_provider(db: Path) -> None:
    bal.record("acme", unit="usd", kind="before", amount=100.0, request_id="req-1", at=1.0)
    bal.record("beta", unit="usd", kind="after", amount=1.0, request_id="req-1", at=2.0)
    assert bal.paired() == []


def test_paired_skips_rows_without_request_id(db: Path) -> None:
    bal.record("acme", unit="usd", kind="before", amount=100.0, at=1.0)
    bal.record("acme", unit="usd", kind="after", amount=1.0, at=2.0)
    assert bal.paired() == []


def test_prune_drops_old_rows_only(db: Path) -> None:
    # 基准必须是「现在」：`prune` 的 cutoff 是 `time.time() - N 天`。
    now = time.time()
    bal.record("acme", unit="usd", kind="manual", amount=1.0, at=now - 40 * 86400)
    bal.record("acme", unit="usd", kind="manual", amount=2.0, at=now)

    removed = bal.prune(older_than_days=30)
    assert removed == 1
    assert [row["amount"] for row in bal.recent()] == [2.0]


def test_record_safely_swallows_storage_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """数据目录位置被一个普通文件占住 → 连 mkdir 都失败，也不能抛到调用方。"""
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(bal, "database_path", lambda: blocker / "balance.sqlite3")

    assert bal.record_safely("acme", unit="usd", kind="manual", amount=1.0) is False


def test_record_raises_for_scripts_that_want_to_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`record` 保留抛异常语义，给测试与脚本用；业务路径用 `record_safely`。"""
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(bal, "database_path", lambda: blocker / "balance.sqlite3")

    with pytest.raises(OSError):
        bal.record("acme", unit="usd", kind="manual", amount=1.0)


def test_prune_runs_once_every_batch_of_writes(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """清理挂在写路径上、按批节流：攒够 `_PRUNE_EVERY` 次才真的 DELETE。

    不在每次写入时清：删零行也要开一条写事务，会让并发请求在写锁上排队。
    """
    calls: list[float] = []

    def spy_prune(*, older_than_days: float = 30.0) -> int:
        calls.append(older_than_days)
        return 0

    monkeypatch.setattr(bal, "prune", spy_prune)
    bal.reset()

    for _ in range(bal._PRUNE_EVERY - 1):
        assert bal.record_safely("acme", unit="usd", kind="before", amount=10.0) is True
    assert calls == []

    assert bal.record_safely("acme", unit="usd", kind="after", amount=9.0) is True
    assert calls == [bal.RETENTION_DAYS]

    # 下一批还没攒够，不会再来一次。
    assert bal.record_safely("acme", unit="usd", kind="before", amount=9.0) is True
    assert len(calls) == 1


def test_reset_restarts_the_prune_counter(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []

    def spy_prune(*, older_than_days: float = 30.0) -> int:
        calls.append(older_than_days)
        return 0

    monkeypatch.setattr(bal, "prune", spy_prune)
    bal.reset()

    for _ in range(bal._PRUNE_EVERY - 1):
        bal.record_safely("acme", unit="usd", kind="before", amount=10.0)
    bal.reset()
    bal.record_safely("acme", unit="usd", kind="before", amount=10.0)
    assert calls == []


def test_prune_zero_days_keeps_everything(db: Path) -> None:
    """0 = 不清理：直接返回 0，不碰库。"""
    bal.record_safely("acme", unit="usd", kind="before", amount=10.0, at=time.time() - 400 * 86400)

    assert bal.prune(older_than_days=0) == 0
    assert len(bal.recent()) == 1


def test_prune_reads_configured_days(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """不传参数时读 `BALANCE_RETENTION_DAYS`：默认 30 天，配成 7 天就清掉 10 天前的。"""
    bal.record_safely("acme", unit="usd", kind="before", amount=10.0, at=time.time() - 10 * 86400)
    bal.record_safely("acme", unit="usd", kind="before", amount=11.0)

    assert bal.prune() == 0  # 默认 30 天，还留着

    monkeypatch.setenv("BALANCE_RETENTION_DAYS", "7")
    get_settings.cache_clear()
    try:
        assert bal.prune() == 1
    finally:
        get_settings.cache_clear()
    assert len(bal.recent()) == 1


def test_maybe_prune_passes_configured_days(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """顺手清理那条路径也要吃配置，不能还是写死的 30。"""
    calls: list[float | None] = []

    def spy_prune(*, older_than_days: float | None = None) -> int:
        calls.append(older_than_days)
        return 0

    monkeypatch.setattr(bal, "prune", spy_prune)
    monkeypatch.setenv("BALANCE_RETENTION_DAYS", "7")
    get_settings.cache_clear()
    try:
        bal.reset()
        for _ in range(bal._PRUNE_EVERY):
            assert bal.record_safely("acme", unit="usd", kind="before", amount=10.0) is True
    finally:
        get_settings.cache_clear()

    assert calls == [7.0]
