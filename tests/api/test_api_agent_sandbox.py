"""`GET /v1/agent/sandbox`：隔离档位与边界必须如实暴露，不能只说「沙箱可用」。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from lab.agent import sandbox
from lab.api.main import create_app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(sandbox, "available_tier", lambda *, refresh=False: "bwrap")
    monkeypatch.setattr(
        sandbox, "describe_tiers", lambda: "bwrap（挂载命名空间 + 私有 PID + 断网）"
    )
    yield TestClient(create_app())


def test_capability_reports_the_tier_and_its_guarantees(client: TestClient) -> None:
    body = client.get("/v1/agent/sandbox").json()

    assert body["tier"] == "bwrap"
    assert body["available"] is True
    assert body["network_confined"] is True
    assert body["write_confined"] is True
    assert body["languages"] == ["python", "bash", "powershell"]


def test_capability_without_any_backend_is_honest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "available_tier", lambda *, refresh=False: None)

    body = client.get("/v1/agent/sandbox").json()

    assert body["available"] is False
    assert body["network_confined"] is False
    assert body["languages"] == []


def test_capability_can_force_a_probe(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    def fake_tier(*, refresh: bool = False) -> str:
        calls.append(refresh)
        return "landlock"

    monkeypatch.setattr(sandbox, "available_tier", fake_tier)

    client.get("/v1/agent/sandbox?refresh=true")

    assert calls == [True]
