"""`/v1/scheduler/tasks`：建、列、删、启停；坏 rrule 直接 422。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.scheduler.store import SchedulerStore


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app()
    app.state.scheduler_store = SchedulerStore(tmp_path / "scheduler.sqlite3")
    yield TestClient(app)


def _create(client: TestClient, rrule: str = "RRULE:FREQ=DAILY;BYHOUR=9") -> dict[str, Any]:
    response = client.post(
        "/v1/scheduler/tasks",
        json={"name": "晨报", "prompt": "总结今天的待办", "rrule": rrule},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_create_list_and_describe(client: TestClient) -> None:
    task = _create(client)

    assert task["enabled"] is True
    assert task["schedule"] == "每 1 天 09:00"
    assert task["next_run_at"] > 0
    listed = client.get("/v1/scheduler/tasks").json()
    assert [item["id"] for item in listed["items"]] == [task["id"]]


def test_invalid_rrule_is_rejected_with_422(client: TestClient) -> None:
    response = client.post(
        "/v1/scheduler/tasks", json={"prompt": "x", "rrule": "RRULE:FREQ=WEEKLY"}
    )

    assert response.status_code == 422


def test_enable_toggles_the_task(client: TestClient) -> None:
    task = _create(client)

    paused = client.post(f"/v1/scheduler/tasks/{task['id']}/enable", json={"enabled": False})
    resumed = client.post(f"/v1/scheduler/tasks/{task['id']}/enable", json={"enabled": True})

    assert paused.json()["enabled"] is False
    assert resumed.json()["enabled"] is True


def test_delete_is_idempotent_and_missing_task_is_404(client: TestClient) -> None:
    task = _create(client)

    assert client.delete(f"/v1/scheduler/tasks/{task['id']}").json() == {"deleted": True}
    noted = client.delete(f"/v1/scheduler/tasks/{task['id']}")

    assert noted.status_code == 404
    assert "没有这个定时任务" in noted.json()["detail"]


def test_enable_missing_task_is_404(client: TestClient) -> None:
    response = client.post("/v1/scheduler/tasks/not-there/enable", json={"enabled": True})

    assert response.status_code == 404
