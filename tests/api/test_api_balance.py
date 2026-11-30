"""W13：余额的 HTTP 契约 + 请求钩子。

这份文件回答三个问题：

1. 设置页保存的 `balance` 子对象能不能原样回读（且**不带** api_key）；
2. 「查询余额」失败时是结构化 `ok:false` 还是 5xx（必须是前者：旁路功能坏了
   不该让设置页看起来像服务端崩了）；
3. **真实模型调用**会不会写出 before/after 两条快照 —— 这是整个模块的验收点，
   前面几个单测只证明「能解析」，这里证明「挂上去了」。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from lab import balance as balance_store
from lab.api.deps import get_client
from lab.api.main import create_app
from lab.core.usage import UsageLedger, UsageRecord
from lab.providers import balance as balance_probe
from lab.providers import store

_PAYLOAD: dict[str, Any] = {
    "id": "acme",
    "label": "Acme 网关",
    "base_url": "https://gw.example/v1",
    "protocol": "openai-chat",
    "api_key": "sk-acme-1234567890",
    "models": ["m1"],
    "balance": {"preset": "openai-billing", "unit": "usd"},
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(store, "providers_path", lambda: tmp_path / "providers.json")
    monkeypatch.setattr(
        balance_store,
        "database_path",
        lambda: tmp_path / "balance.sqlite3",
    )
    balance_probe.reset_cache()
    get_client.cache_clear()
    yield TestClient(create_app())
    get_client.cache_clear()
    balance_probe.reset_cache()


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload = dict(_PAYLOAD)
    payload.update(overrides)
    response = client.post("/admin/providers", json=payload)
    assert response.status_code == 201, response.text
    provider: dict[str, Any] = response.json()["provider"]
    return provider


def _mock_billing(*remaining_cents: int) -> None:
    """额度固定 $100，已用金额按传入的「分」依次返回（before → after）。"""
    respx.get("https://gw.example/dashboard/billing/subscription").mock(
        return_value=httpx.Response(200, json={"hard_limit_usd": 100.0})
    )
    respx.get("https://gw.example/dashboard/billing/usage").mock(
        side_effect=[httpx.Response(200, json={"total_usage": cents}) for cents in remaining_cents]
    )


def test_create_accepts_balance_and_never_echoes_the_key(client: TestClient) -> None:
    provider = _create(client)
    assert provider["balance"] == {
        "preset": "openai-billing",
        "unit": "usd",
        "url": "",
        "path": "",
        "per_unit": 1.0,
    }
    assert "api_key" not in provider
    assert provider["has_key"] is True


def test_unconfigured_provider_reports_not_configured(client: TestClient) -> None:
    _create(client, balance=None)
    body = client.get("/admin/providers/acme/balance").json()
    assert body == {
        "provider_id": "acme",
        "configured": False,
        "ok": False,
        "detail": "这个 provider 还没配置余额查询",
    }


def test_manual_probe_records_a_snapshot(client: TestClient) -> None:
    _create(client)
    with respx.mock:
        _mock_billing(1250)
        body = client.get("/admin/providers/acme/balance").json()

    assert body["configured"] is True
    assert body["ok"] is True
    assert body["amount"] == pytest.approx(87.5)
    assert body["unit"] == "usd"

    rows = balance_store.recent(provider_id="acme")
    assert [row["kind"] for row in rows] == ["manual"]
    assert rows[0]["amount"] == pytest.approx(87.5)


def test_probe_failure_is_structured_not_a_500(client: TestClient) -> None:
    _create(client)
    with respx.mock:
        respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(401, json={"error": "bad key"})
        )
        response = client.get("/admin/providers/acme/balance")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["configured"] is True
    assert "没有返回可解析的数值" in body["detail"]
    assert balance_store.recent(provider_id="acme") == []


def test_overview_lists_only_configured_providers(client: TestClient) -> None:
    _create(client)
    _create(client, id="beta", label="Beta", balance=None)
    balance_store.record(
        "acme", unit="usd", kind="before", amount=100.0, request_id="req-1", at=time.time() - 10
    )
    balance_store.record(
        "acme", unit="usd", kind="after", amount=90.0, request_id="req-1", at=time.time() - 5
    )

    body = client.get("/admin/balance").json()
    assert body["window_hours"] == 24
    assert [item["provider_id"] for item in body["providers"]] == ["acme"]

    entry = body["providers"][0]
    assert entry["latest_amount"] == pytest.approx(90.0)
    assert entry["window"]["spent"] == pytest.approx(10.0)
    assert entry["window"]["samples"] == 2
    assert entry["window"]["recharged"] is False

    assert [item["request_id"] for item in body["recent"]] == ["req-1"]
    assert body["recent"][0]["spent"] == pytest.approx(10.0)


def test_patch_null_turns_balance_off_and_other_patch_keeps_it(client: TestClient) -> None:
    _create(client)

    kept = client.patch("/admin/providers/acme", json={"label": "改名"}).json()["provider"]
    assert kept["balance"]["preset"] == "openai-billing"

    cleared = client.patch("/admin/providers/acme", json={"balance": None}).json()["provider"]
    assert cleared["balance"] is None
    assert store.get_one("acme") is not None
    assert store.get_one("acme").balance is None  # type: ignore[union-attr]


def test_patch_replaces_balance_settings(client: TestClient) -> None:
    _create(client)
    patched = client.patch(
        "/admin/providers/acme",
        json={
            "balance": {
                "preset": "custom",
                "unit": "cny",
                "url": "/credits",
                "path": "data.balance",
                "per_unit": 100,
            }
        },
    ).json()["provider"]
    assert patched["balance"]["preset"] == "custom"
    assert patched["balance"]["per_unit"] == 100.0
    assert patched["balance"]["unit"] == "cny"


def test_invalid_balance_preset_is_422(client: TestClient) -> None:
    response = client.post(
        "/admin/providers",
        json={**_PAYLOAD, "balance": {"preset": "vibes", "unit": "usd"}},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_provider"


def test_usage_buckets_report_where_the_cost_came_from() -> None:
    """`cost_source` 决定界面写 `$0.012` 还是「未收录价格」——两者不能混。"""
    ledger = UsageLedger()
    ledger.record(
        UsageRecord(
            request_id="req-1",
            route="/v1/chat/completions",
            model="gpt-4o-mini",
            provider="acme",
            prompt_tokens=10,
            completion_tokens=5,
            cached_tokens=0,
            cost_usd=0.001,
            latency_ms=12,
        )
    )
    ledger.record(
        UsageRecord(
            request_id="req-2",
            route="/v1/chat/completions",
            model="claude-sonnet-4-5",
            provider="acme",
            prompt_tokens=10,
            completion_tokens=5,
            cached_tokens=0,
            cost_usd=0.0,
            latency_ms=12,
        )
    )

    by_model = ledger.snapshot(recent=0)["by_model"]
    assert by_model["gpt-4o-mini"]["cost_source"] == "price_table"
    assert by_model["claude-sonnet-4-5"]["cost_source"] == "none"


def _chat_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "model": "m1",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "你好"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
        },
    )


def test_chat_request_writes_before_and_after_snapshots(client: TestClient) -> None:
    """端到端：一次真实聊天 → before/after 两条快照 + 能配对算单次花费。"""
    _create(client)
    with respx.mock:
        _mock_billing(1250, 1750)
        respx.post("https://gw.example/v1/chat/completions").mock(return_value=_chat_response())
        response = client.post(
            "/v1/chat/completions",
            json={"model": "acme/m1", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 200, response.text

        # after 那条在后台线程里写；等它落库（最多 3 秒）。
        deadline = time.time() + 3.0
        rows: list[dict[str, Any]] = []
        while time.time() < deadline:
            rows = balance_store.recent(provider_id="acme")
            if len(rows) >= 2:
                break
            time.sleep(0.02)

    kinds = sorted(row["kind"] for row in rows)
    assert kinds == ["after", "before"]
    before = next(row for row in rows if row["kind"] == "before")
    after = next(row for row in rows if row["kind"] == "after")
    assert before["amount"] == pytest.approx(87.5)
    assert after["amount"] == pytest.approx(82.5)
    # 中间件把 request_id 绑进了 ContextVar，所以两条能配对。
    assert before["request_id"] == after["request_id"]
    assert before["request_id"].startswith("req-")
    assert balance_store.paired()[0]["spent"] == pytest.approx(5.0)
