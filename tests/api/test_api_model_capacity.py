"""M⑦：模型列表带协议能力与窗口，容量估算如实返回 available/reason。

两处「错了不会报错」的地方：能力位漏了（前端把工具开关藏起来，用户以为模型不支持）；
估算失败时编一个数字（用户照着数字发请求，撞上游 413）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab import audit
from lab.api.deps import get_client
from lab.api.main import create_app
from lab.providers import store


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    target = tmp_path / "data" / "providers.json"
    monkeypatch.setattr(store, "providers_path", lambda: target)
    # 写 provider 会落审计；隔离掉，避免共享临时库里的行数互相干扰。
    monkeypatch.setattr(audit, "database_path", lambda: tmp_path / "data" / "audit.sqlite3")
    get_client.cache_clear()
    yield TestClient(create_app())
    get_client.cache_clear()


def _add_provider(client: TestClient, *, protocol: str = "openai-chat") -> str:
    provider_id = f"acme{uuid.uuid4().hex[:4]}"
    payload: dict[str, Any] = {
        "id": provider_id,
        "label": "Acme 网关",
        "base_url": "https://gateway.example/v1",
        "protocol": protocol,
        "api_key": "sk-acme-1234567890",
        "models": ["gpt-4o-mini"],
    }
    response = client.post("/admin/providers", json=payload)
    assert response.status_code == 201, response.text
    return provider_id


def _models(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/v1/models")
    assert response.status_code == 200, response.text
    data: list[dict[str, Any]] = response.json()["data"]
    return data


def test_models_carry_protocol_capabilities_and_context_length(client: TestClient) -> None:
    provider_id = _add_provider(client)
    entry = next(item for item in _models(client) if item["owned_by"] == provider_id)

    assert entry["capabilities"] == {
        "streaming": True,
        "tools": True,
        "vision": False,
        "reasoning": False,
        "usage": True,
    }
    assert entry["context_length"] == 256_000


def test_anthropic_protocol_declares_reasoning(client: TestClient) -> None:
    provider_id = _add_provider(client, protocol="anthropic-messages")
    entry = next(item for item in _models(client) if item["owned_by"] == provider_id)

    assert entry["capabilities"]["reasoning"] is True


def test_capacity_estimates_locally_and_says_why(client: TestClient) -> None:
    provider_id = _add_provider(client)
    model = f"{provider_id}/gpt-4o-mini"

    fits = client.post(
        "/v1/models/capacity",
        json={"model": model, "messages": [{"role": "user", "content": "你好"}], "max_tokens": 800},
    ).json()
    assert fits["available"] is True
    assert fits["fits"] is True
    assert fits["reason"] is None
    assert fits["prompt_tokens"] is not None and fits["prompt_tokens"] > 0

    too_long = client.post(
        "/v1/models/capacity",
        json={
            "model": model,
            "messages": [{"role": "user", "content": "字" * 600_000}],
            "max_tokens": 800,
        },
    ).json()
    assert too_long["available"] is True
    assert too_long["fits"] is False
    assert too_long["reason"] == "context_exceeded"


def test_capacity_of_unknown_model_is_unavailable_not_invented(client: TestClient) -> None:
    body = client.post("/v1/models/capacity", json={"model": "nobody/gpt", "messages": []}).json()

    assert body["available"] is False
    assert body["fits"] is False
    assert body["reason"] == "unknown_model"
    assert body["context_length"] is None
