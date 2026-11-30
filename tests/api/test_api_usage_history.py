"""`GET /admin/usage`：进程内累计（兼容旧键）+ 落盘历史（分页 / 筛选）。"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from lab import usage_store
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.config import get_settings
from lab.core.cost import Usage
from lab.providers.base import LLMResponse


class _FakeClient:
    """鸭子类型假客户端：只实现端点用到的 `default_model` / `complete`。"""

    default_model = "deepseek/deepseek-flash"

    def complete(self, prompt, **_kwargs) -> LLMResponse:  # type: ignore[no-untyped-def]
        assert isinstance(prompt, list)
        return LLMResponse(
            content="你好！",
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=5, completion_tokens=2),
            cost_usd=0.000012,
        )


def _client() -> TestClient:
    """不覆盖账本依赖：`get_usage_ledger` 是 `lru_cache` 单例，
    覆盖成 `UsageLedger`（类）会让 POST 与 GET 各拿一个新实例，
    「进程内累计」那条断言就永远是 0 —— 真正的隔离靠 fixture 里的 `cache_clear()`。
    """
    app = create_app()
    app.dependency_overrides[get_client] = _FakeClient
    return TestClient(app)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usage_store, "database_path", lambda: tmp_path / "usage.sqlite3")
    get_settings.cache_clear()
    get_usage_ledger.cache_clear()


def _seed(count: int, **overrides: object) -> None:
    for index in range(count):
        payload = {
            "request_id": f"req-{index}",
            "route": "/v1/chat/completions",
            "model": "deepseek-flash",
            "provider": "deepseek",
            "prompt_tokens": 5,
            "completion_tokens": 2,
            "cached_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 10,
            "created_at": time.time(),
        }
        payload.update(overrides)
        usage_store.record(SimpleNamespace(**payload))


def test_chat_request_is_persisted_and_returned() -> None:
    client = _client()

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}]},
    )
    body = client.get("/admin/usage?limit=5").json()

    assert resp.status_code == 200
    assert body["requests"] == 1  # 进程内累计：保持 P1 的语义不变
    assert body["history_total"] == 1
    assert body["events"][0]["request_id"] == resp.headers["X-Request-ID"]
    assert body["events"][0]["route"] == "/v1/chat/completions"
    assert body["events"][0]["total_tokens"] == 7
    assert body["has_more"] is False
    assert body["next_before_id"] is None


def test_paging_walks_backwards_with_before_id() -> None:
    client = _client()
    _seed(5)

    first = client.get("/admin/usage?limit=2").json()
    assert [event["request_id"] for event in first["events"]] == ["req-4", "req-3"]
    assert first["has_more"] is True
    assert first["next_before_id"] == first["events"][-1]["id"]

    second = client.get(f"/admin/usage?limit=2&before_id={first['next_before_id']}").json()
    assert [event["request_id"] for event in second["events"]] == ["req-2", "req-1"]
    assert second["history_total"] == 5


def test_filters_narrow_both_events_and_total() -> None:
    client = _client()
    _seed(3)
    _seed(2, route="/v1/ask", model="other-model")

    body = client.get("/admin/usage?route=/v1/ask").json()

    assert body["history_total"] == 2
    assert {event["route"] for event in body["events"]} == {"/v1/ask"}


def test_limit_out_of_range_is_rejected() -> None:
    client = _client()

    assert client.get("/admin/usage?limit=0").status_code == 422
    assert client.get(f"/admin/usage?limit={usage_store.MAX_LIMIT + 1}").status_code == 422
