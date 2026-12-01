"""`lab.usage_store`：落盘、游标分页、筛选、保留期清理。"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from lab import usage_store
from lab.core.config import get_settings


def _entry(
    *,
    route: str = "/v1/chat/completions",
    model: str = "deepseek-flash",
    provider: str = "deepseek",
    prompt_tokens: int = 5,
    completion_tokens: int = 2,
    cost_usd: float = 0.0,
    latency_ms: int = 12,
    request_id: str = "req-1",
    created_at: float | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        request_id=request_id,
        route=route,
        model=model,
        provider=provider,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=0,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        created_at=time.time() if created_at is None else created_at,
    )


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usage_store, "database_path", lambda: tmp_path / "usage.sqlite3")


def test_record_then_query_newest_first() -> None:
    usage_store.record(_entry(request_id="req-old"))
    usage_store.record(_entry(request_id="req-new"))

    events = usage_store.query()

    assert [event.request_id for event in events] == ["req-new", "req-old"]
    first = events[0]
    assert first.route == "/v1/chat/completions"
    assert first.model == "deepseek-flash"
    assert first.provider == "deepseek"
    assert first.prompt_tokens == 5
    assert first.completion_tokens == 2
    assert first.total_tokens == 7
    assert first.latency_ms == 12
    assert first.at.endswith("Z")
    assert first.id is not None


def test_total_counts_everything() -> None:
    assert usage_store.total() == 0
    usage_store.record(_entry())
    usage_store.record(_entry())
    assert usage_store.total() == 2


def test_cursor_paging_by_before_id() -> None:
    for index in range(5):
        usage_store.record(_entry(request_id=f"req-{index}"))

    first_page = usage_store.query(limit=2)
    assert [event.request_id for event in first_page] == ["req-4", "req-3"]

    second_page = usage_store.query(limit=2, before_id=first_page[-1].id)
    assert [event.request_id for event in second_page] == ["req-2", "req-1"]


def test_filters_by_route_model_provider_and_since() -> None:
    usage_store.record(_entry(request_id="a", route="/v1/ask", model="m1", provider="p1"))
    usage_store.record(_entry(request_id="b", route="/v1/chat/completions", model="m2"))
    usage_store.record(_entry(request_id="c"))

    assert [event.request_id for event in usage_store.query(route="/v1/ask")] == ["a"]
    assert [event.request_id for event in usage_store.query(model="m2")] == ["b"]
    assert [event.request_id for event in usage_store.query(provider="p1")] == ["a"]
    assert len(usage_store.query(since=time.time() - 5)) == 3
    assert usage_store.query(since=time.time() + 60) == []


def test_limit_is_capped() -> None:
    usage_store.record(_entry())
    # 超过上限不报错，按上限取
    assert len(usage_store.query(limit=usage_store.MAX_LIMIT + 500)) == 1


def test_cost_source_for_priced_and_unpriced() -> None:
    usage_store.record(_entry(request_id="paid", cost_usd=0.0001))
    usage_store.record(_entry(request_id="free", cost_usd=0.0))

    by_id = {event.request_id: event for event in usage_store.query()}
    assert by_id["paid"].cost_source == "price_table"
    assert by_id["free"].cost_source == "none"


def test_cleanup_removes_rows_older_than_retention() -> None:
    usage_store.record(_entry(request_id="old", created_at=time.time() - 40 * 86400))
    usage_store.record(_entry(request_id="fresh"))

    removed = usage_store.cleanup()

    assert removed == 1
    assert [event.request_id for event in usage_store.query()] == ["fresh"]


def test_record_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 指到一个「父路径是文件」的位置：建库必然失败
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(usage_store, "database_path", lambda: blocker / "usage.sqlite3")

    usage_store.record(_entry())  # 不抛

    assert usage_store.query() == []
    assert usage_store.total() == 0


def test_cleanup_can_be_turned_off() -> None:
    """`days=0` 是「别清理」，不是「清掉 0 天前的东西」。"""
    usage_store.record(_entry(request_id="old", created_at=time.time() - 40 * 86400))

    assert usage_store.cleanup(days=0) == 0
    assert [event.request_id for event in usage_store.query()] == ["old"]


def test_cleanup_reads_configured_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """不传 days 时读 `USAGE_RETENTION_DAYS`：默认 30 天不删，配成 7 天就删。"""
    usage_store.record(_entry(request_id="ten-days-old", created_at=time.time() - 10 * 86400))

    assert usage_store.cleanup() == 0  # 默认 30 天，还留着

    monkeypatch.setenv("USAGE_RETENTION_DAYS", "7")
    get_settings.cache_clear()
    try:
        assert usage_store.cleanup() == 1
    finally:
        get_settings.cache_clear()
    assert usage_store.query() == []
