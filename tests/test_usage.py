"""W3-D2：用量账本单元测试（不联网、不花钱）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from lab.core.usage import UsageLedger, UsageRecord


def _record(
    *,
    request_id: str = "req-1",
    model: str = "deepseek/deepseek-flash",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    cached_tokens: int = 0,
    cost_usd: float = 0.00001,
) -> UsageRecord:
    return UsageRecord(
        request_id=request_id,
        route="/v1/chat/completions",
        model=model,
        provider="deepseek",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        cost_usd=cost_usd,
        latency_ms=120,
    )


def test_ledger_aggregates_tokens_cost_and_models() -> None:
    """累计值、按模型分组、最近明细都要正确。"""
    ledger = UsageLedger()

    ledger.record(_record(request_id="req-a", prompt_tokens=100, completion_tokens=20))
    ledger.record(
        _record(
            request_id="req-b",
            model="deepseek/deepseek-chat",
            prompt_tokens=50,
            completion_tokens=10,
            cached_tokens=30,
            cost_usd=0.00002,
        )
    )

    snapshot = ledger.snapshot()

    assert snapshot["requests"] == 2
    assert snapshot["prompt_tokens"] == 150
    assert snapshot["completion_tokens"] == 30
    assert snapshot["cached_tokens"] == 30
    assert snapshot["total_tokens"] == 180
    assert snapshot["cost_usd"] == pytest.approx(0.00003)
    assert snapshot["by_model"]["deepseek/deepseek-flash"]["requests"] == 1
    assert snapshot["by_model"]["deepseek/deepseek-chat"]["cached_tokens"] == 30
    assert [item["request_id"] for item in snapshot["recent"]] == ["req-a", "req-b"]


def test_snapshot_can_limit_recent_items_and_reset() -> None:
    """recent 可截断；reset 后累计值归零。"""
    ledger = UsageLedger()
    for index in range(5):
        ledger.record(_record(request_id=f"req-{index}"))

    assert len(ledger.snapshot(recent=2)["recent"]) == 2
    assert ledger.snapshot(recent=0)["recent"] == []

    ledger.reset()
    snapshot = ledger.snapshot()
    assert snapshot["requests"] == 0
    assert snapshot["cost_usd"] == 0.0
    assert snapshot["by_model"] == {}


def test_ledger_is_thread_safe() -> None:
    """并发写入不能丢记录；FastAPI 同步路由跑在线程池里。"""
    ledger = UsageLedger()

    def write(index: int) -> None:
        ledger.record(_record(request_id=f"req-{index}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(200)))

    snapshot = ledger.snapshot(recent=0)
    assert snapshot["requests"] == 200
    assert snapshot["prompt_tokens"] == 2000
    assert snapshot["cost_usd"] == pytest.approx(0.002)


def test_ledger_rejects_invalid_max_recent() -> None:
    """max_recent 至少为 1，否则 deque 配置本身就是错的。"""
    with pytest.raises(ValueError):
        UsageLedger(max_recent=0)
