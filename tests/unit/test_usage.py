"""W3-D2：用量账本单元测试（不联网、不花钱）。"""

from __future__ import annotations

import time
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


def test_to_dict_marks_where_the_cost_came_from() -> None:
    """最近调用表也要能区分「有价」和「没收录」：同一页两张表口径必须一致。"""
    assert _record().to_dict()["cost_source"] == "price_table"

    unpriced = _record(model="mystery-model-v9")
    assert unpriced.to_dict()["cost_source"] == "none"


def test_cost_source_follows_the_price_table_not_the_amount() -> None:
    """$0.000000 既可能是「没价格」也可能是「tokens 太少」，判断必须看价格表；
    反过来，没收录的模型真的花了钱，也不能被写成 `price_table`。"""
    ledger = UsageLedger()
    ledger.record(_record(request_id="req-a", cost_usd=0.0))
    ledger.record(_record(request_id="req-b", model="mystery-model-v9", cost_usd=0.5))

    by_model = ledger.snapshot(recent=0)["by_model"]
    assert by_model["deepseek/deepseek-flash"]["cost_source"] == "price_table"
    assert by_model["mystery-model-v9"]["cost_source"] == "none"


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


def test_record_carries_the_wall_clock_time_it_was_recorded() -> None:
    """`created_at` 是「记下来的时刻」，不是模型返回的时刻。

    界面用它给「最近调用」排序并显示成相对时间；运维用它把用量日志和
    access log 对上。它必须有默认值：四个构造点全是关键字参数，
    构造函数里不该再多一个必填项。

    注意语义：**流式那条记的是收尾时刻**（`include_usage` 到最后一帧才送
    usage），不是首字时刻 —— 单次快慢看 `latency_ms`。
    """
    ledger = UsageLedger()

    before = time.time()
    ledger.record(_record())
    after = time.time()

    record = ledger.snapshot(recent=1)["recent"][0]
    assert isinstance(record["created_at"], float)
    assert before <= record["created_at"] <= after
    # 与 `latency_ms` 是不同的东西：前者是墙钟，后者是这次请求本身的耗时。
    assert record["latency_ms"] == 120


def test_created_at_defaults_so_existing_callers_need_no_change() -> None:
    """不传 `created_at` 也能构造（默认值走 `factory=time.time`）。"""
    record = UsageRecord(
        request_id=None,
        route="/v1/chat/completions",
        model="deepseek/deepseek-flash",
        provider="deepseek",
        prompt_tokens=1,
        completion_tokens=1,
        cached_tokens=0,
        cost_usd=0.0,
        latency_ms=1,
    )

    assert record.created_at > 0
    assert "created_at" in record.to_dict()
