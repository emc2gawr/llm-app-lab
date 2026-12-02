"""S6：run 与连接解耦 —— 重连带 `X-Run-Id` + `Last-Event-ID` 只补没发过的帧。

三个点各自会静默出错：
1. 帧上的 `id:` 与响应头 `X-Run-Id` 缺一个，前端就没法续传，只会表现为「刷新后重新跑一遍」；
2. 重连时如果又新建一条 run，账本会多记一次模型调用，而用户看到的答案会变；
3. 「已跑完的 run」也要能补帧，否则刷新页面就永远读不到最后几帧。

同样不联网、不连库：`MockProvider` 脚本化两轮，RAG 依赖全部 `dependency_overrides`。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi.testclient import TestClient

from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider

BODY: dict[str, Any] = {"messages": [{"role": "user", "content": "1+1 等于多少"}], "stream": True}


class _FakeSession:
    """本文件的工具调用不碰数据库，能 `commit` 就够。"""

    async def commit(self) -> None:
        return None


class _FakeEmbedder:
    dim = 8
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * 8 for _ in texts]


def _app() -> tuple[TestClient, UsageLedger]:
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    provider = MockProvider(
        settings=settings,
        content="1+1 等于 2。",
        tool_call_rounds=[
            [ToolCall(id="call-1", name="calculate", arguments='{"expression": "1+1"}')]
        ],
    )
    llm = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)
    ledger = UsageLedger()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: llm
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    async def _session() -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    async def _hybrid(*_args: object, **_kwargs: object) -> list[object]:
        return []

    async def _reranker(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("本用例不该调用重排")

    app.dependency_overrides[get_rag_session] = _session
    app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    app.dependency_overrides[get_reranker] = lambda: _reranker
    return TestClient(app), ledger


def _frames(lines: list[str]) -> list[tuple[int, str]]:
    """把 `id:` / `data:` 逐行流还原成 `(seq, payload)`；没有 `id:` 的帧 seq 记 0。"""
    frames: list[tuple[int, str]] = []
    pending = 0
    for line in lines:
        if line.startswith("id: "):
            pending = int(line[len("id: ") :])
        elif line.startswith("data: "):
            frames.append((pending, line[len("data: ") :]))
            pending = 0
    return frames


def _json_frames(frames: list[tuple[int, str]]) -> list[dict[str, Any]]:
    return [json.loads(payload) for _seq, payload in frames if payload.startswith("{")]


def _read(client: TestClient, headers: dict[str, str] | None = None) -> tuple[str, list[str]]:
    with client.stream("POST", "/v1/agent/chat", json=BODY, headers=headers or {}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        run_id = resp.headers["x-run-id"]
        return run_id, [line for line in resp.iter_lines() if line]


def test_every_frame_carries_a_monotonic_event_id() -> None:
    """帧序号从 1 连续递增；响应头给 `X-Run-Id`，前端重连要靠它找回同一条 run。"""
    client, _ledger = _app()
    run_id, lines = _read(client)

    assert run_id
    frames = _frames(lines)
    assert frames[-1][1] == "[DONE]"
    payload_frames = [(seq, payload) for seq, payload in frames if payload.startswith("{")]
    assert [seq for seq, _ in payload_frames] == list(range(1, len(payload_frames) + 1))
    types = [frame.get("type") for frame in _json_frames(payload_frames)]
    assert "tool_call" in types
    assert "agent_finished" in types


def test_reconnect_replays_only_frames_after_last_event_id() -> None:
    """同一 run 带 `Last-Event-ID` 重连：从下一帧补起，payload 与原流逐字节一致。"""
    client, ledger = _app()
    run_id, lines = _read(client)
    original = [(seq, payload) for seq, payload in _frames(lines) if payload.startswith("{")]
    recorded = ledger.snapshot(recent=5)["requests"]

    resumed_id, resumed_lines = _read(client, {"X-Run-Id": run_id, "Last-Event-ID": "2"})
    resumed = [(seq, payload) for seq, payload in _frames(resumed_lines) if payload.startswith("{")]

    assert resumed_id == run_id
    assert resumed == original[2:]
    assert ledger.snapshot(recent=5)["requests"] == recorded


def test_replay_after_completion_still_delivers_the_tail() -> None:
    """run 已经跑完也要能补帧：刷新页面读到的最后几帧不能丢。"""
    client, _ledger = _app()
    run_id, lines = _read(client)
    frames = [(seq, payload) for seq, payload in _frames(lines) if payload.startswith("{")]
    assert frames
    last_seq = frames[-1][0]

    _run_id, tail_lines = _read(client, {"X-Run-Id": run_id, "Last-Event-ID": str(last_seq)})

    assert [payload for _seq, payload in _frames(tail_lines) if payload.startswith("{")] == []
    assert tail_lines[-1] == "data: [DONE]"


def test_unknown_run_id_is_not_resumed() -> None:
    """过期/伪造的 `X-Run-Id` 直接 404，不能悄悄起一条新 run（那样账本会多记一次）。"""
    client, _ledger = _app()
    resp = client.post("/v1/agent/chat", json=BODY, headers={"X-Run-Id": "deadbeef"})
    assert resp.status_code == 404


def test_status_endpoint_reports_a_finished_run() -> None:
    """跑完后状态接口回 `done=True` 与最后序号：刷新页面靠它判断还值不值得重连。"""
    client, _ledger = _app()
    run_id, lines = _read(client)

    response = client.get(f"/v1/agent/runs/{run_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["run_id"] == run_id
    assert body["done"] is True
    assert body["last_event_id"] == len(_json_frames(_frames(lines)))
    assert body["viewers"] == 0


def test_status_of_an_unknown_run_is_404() -> None:
    client, _ledger = _app()

    response = client.get("/v1/agent/runs/nope")

    assert response.status_code == 404
    assert "过期" in response.json()["detail"]


def test_cancel_is_idempotent_on_a_finished_run() -> None:
    """已经跑完的 run 再取消：回 `cancelled=false`，不报错，也不改终态。"""
    client, _ledger = _app()
    run_id, _lines = _read(client)

    response = client.post(f"/v1/agent/runs/{run_id}/cancel")

    assert response.status_code == 200
    assert response.json() == {"run_id": run_id, "cancelled": False, "done": True}


def test_cancel_of_an_unknown_run_is_404() -> None:
    client, _ledger = _app()

    response = client.post("/v1/agent/runs/nope/cancel")

    assert response.status_code == 404
