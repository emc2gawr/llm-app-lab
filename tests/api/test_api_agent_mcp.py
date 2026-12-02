"""W8-B1-4：MCP 工具真的进了 Agent 请求。

`tests/unit/test_mcp_manager.py` 证明了 manager 能连上服务器、能把远端工具翻译成
`ToolSpec`；`tests/unit/test_mcp_wiring.py` 证明了注册表收得下这些 spec、
lifespan 会起停 manager。这个文件补最后一段：**HTTP 请求进来时，
`agent_routes._build_response` 有没有真的把当次快照递给注册表**。

这段最典型的坏法是"lifespan 起好了 manager，但路由里读的是别的名字"：
MCP 服务器连着、工具也发现完了，模型却一个都用不到，日志里什么都不报。
所以这里用真实 `TestClient` + 真实 lifespan，只在最外层 patch 掉"造 manager"那一步。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from lab.agent.tools import ToolResult
from lab.api import agent_routes
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.mcp import manager as mgr
from lab.providers.mock import MockProvider

_DIM = 8


async def _mcp_handler() -> ToolResult:
    """MCP 工具的执行体；本文件的脚本化轮次不会真的调用它。"""
    return ToolResult(content="搜到的网页")


def _spec(name: str = "mcp__exa__search") -> mgr.ToolSpec:
    return mgr.ToolSpec(
        name=name,
        description="搜网页",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        kind="read",
        handler=_mcp_handler,
        timeout_s=45.0,
    )


class _FakeManager:
    def __init__(self, specs: list[mgr.ToolSpec]) -> None:
        self._specs = specs
        self.calls: list[str] = []

    async def start(self) -> None:
        self.calls.append("start")

    async def stop(self) -> None:
        self.calls.append("stop")

    def tool_specs(self) -> list[mgr.ToolSpec]:
        return list(self._specs)


class _FakeSession:
    """本文件的工具轮只调 `calculate`，不会碰数据库。"""

    async def commit(self) -> None:  # pragma: no cover - 不会被调到
        return None


class _FakeEmbedder:
    dim = _DIM
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * _DIM for _ in texts]


def _build_app(ledger: UsageLedger) -> Any:
    """一个能跑脚本化工具轮、且不连网不连库的应用。"""
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    provider = MockProvider(settings=settings, content="1+1 等于 2。")
    client = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)

    app = create_app(web_dist=None)
    app.dependency_overrides[get_client] = lambda: client
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    session = _FakeSession()

    async def _session_override() -> AsyncIterator[_FakeSession]:
        yield session

    async def _hybrid(
        sess: object, vector: object, text: str, **kwargs: object
    ) -> list[object]:  # pragma: no cover - 本文件不调检索
        return []

    async def _reranker(
        query: str, hits: list[object], *, top_n: int
    ) -> object:  # pragma: no cover
        raise AssertionError("本文件不该调用重排")

    app.dependency_overrides[get_rag_session] = _session_override
    app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    app.dependency_overrides[get_reranker] = lambda: _reranker
    return app


def _ask(client: TestClient) -> list[str]:
    body = {"messages": [{"role": "user", "content": "1+1 等于多少"}], "stream": True}
    with client.stream("POST", "/v1/agent/chat", json=body) as resp:
        assert resp.status_code == 200
        return [line for line in resp.iter_lines() if line]


def _capture_registry_kwargs() -> tuple[dict[str, Any], Any]:
    """包一层 `build_default_registry`，把它收到的参数记下来。"""
    captured: dict[str, Any] = {}
    real = agent_routes.build_default_registry

    def wrapper(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return real(**kwargs)

    return captured, wrapper


def test_mcp_tools_reach_the_agent_registry() -> None:
    """这是 B1-4 的验收点：请求进来时，注册表里有 MCP 工具。"""
    ledger = UsageLedger()
    app = _build_app(ledger)
    manager = _FakeManager([_spec()])
    captured, wrapper = _capture_registry_kwargs()

    with patch.object(mgr, "build_manager", lambda: manager):
        with patch.object(agent_routes, "build_default_registry", wrapper):
            with TestClient(app) as client:
                lines = _ask(client)

    assert lines[-1] == "data: [DONE]"
    assert captured["mcp_tools"] is not None
    assert [spec.name for spec in captured["mcp_tools"]] == ["mcp__exa__search"]
    assert manager.calls == ["start", "stop"]


def test_without_a_manager_the_agent_still_works() -> None:
    """没配 MCP（或 lifespan 还没跑）时 `mcp_tools` 是 None，其它工具照旧。"""
    ledger = UsageLedger()
    app = _build_app(ledger)
    captured, wrapper = _capture_registry_kwargs()

    with patch.object(agent_routes, "build_default_registry", wrapper):
        # 不用 `with TestClient(...)`：lifespan 不跑，`app.state` 上没有 manager
        lines = _ask(TestClient(app))

    assert lines[-1] == "data: [DONE]"
    assert captured["mcp_tools"] is None


def test_a_manager_with_no_servers_adds_no_tools() -> None:
    """manager 在但没有启用的服务器：`mcp_tools` 是空列表，不是 None。

    两者对注册表的效果一样（都不加），但这里钉住"确实问了 manager" ——
    如果哪天代码退化成"有 manager 也不取快照"，这条会红。
    """
    ledger = UsageLedger()
    app = _build_app(ledger)
    manager = _FakeManager([])
    captured, wrapper = _capture_registry_kwargs()

    with patch.object(mgr, "build_manager", lambda: manager):
        with patch.object(agent_routes, "build_default_registry", wrapper):
            with TestClient(app) as client:
                _ask(client)

    assert captured["mcp_tools"] == []


def test_the_snapshot_is_taken_per_request() -> None:
    """每次请求都重新取快照：reload 之后新请求必须看到新工具。"""
    ledger = UsageLedger()
    app = _build_app(ledger)
    manager = _FakeManager([_spec()])
    captured, wrapper = _capture_registry_kwargs()

    with patch.object(mgr, "build_manager", lambda: manager):
        with patch.object(agent_routes, "build_default_registry", wrapper):
            with TestClient(app) as client:
                _ask(client)
                first = captured["mcp_tools"]
                manager._specs = [_spec("mcp__exa__crawl")]
                captured.clear()
                _ask(client)
                second = captured["mcp_tools"]

    assert [spec.name for spec in first] == ["mcp__exa__search"]
    assert [spec.name for spec in second] == ["mcp__exa__crawl"]


def test_mcp_tool_frame_is_not_emitted_when_the_model_does_not_call_it() -> None:
    """没被调用就不该有 MCP 的工具卡片 —— 顺带确认这轮真的跑完了。"""
    ledger = UsageLedger()
    app = _build_app(ledger)
    manager = _FakeManager([_spec()])

    with patch.object(mgr, "build_manager", lambda: manager):
        with TestClient(app) as client:
            lines = _ask(client)

    payloads = [
        json.loads(line.removeprefix("data: ")) for line in lines if line.startswith("data: {")
    ]
    names = [p.get("name") for p in payloads if p.get("type") == "tool_call"]
    assert "mcp__exa__search" not in names


@pytest.mark.parametrize("name", ["mcp__exa__search", "mcp__tavily__search"])
def test_two_servers_with_the_same_tool_name_are_distinct(name: str) -> None:
    """两台服务器都有 `search` 时，注册表里必须是两个不同的工具。"""
    ledger = UsageLedger()
    app = _build_app(ledger)
    manager = _FakeManager([_spec("mcp__exa__search"), _spec("mcp__tavily__search")])
    captured, wrapper = _capture_registry_kwargs()

    with patch.object(mgr, "build_manager", lambda: manager):
        with patch.object(agent_routes, "build_default_registry", wrapper):
            with TestClient(app) as client:
                _ask(client)

    names = [spec.name for spec in captured["mcp_tools"]]
    assert names == ["mcp__exa__search", "mcp__tavily__search"]
    assert name in names
