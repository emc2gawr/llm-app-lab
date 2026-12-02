"""M⑥：工作目录的 `AGENTS.md` 必须真的进 system 提示。

读文件本身在 `tests/unit/test_agents_md.py` 覆盖；这里只钉「接线」：
`_build_response` 里漏掉这一句不会报错，只会让模型永远不知道项目约定。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.agent import agents_md
from lab.agent.agents_md import AgentsMd
from lab.api import agent_routes
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.mock import MockProvider

_DIM = 8


class _FakeSession:
    """`get_rag_session` 的替身：本用例不会碰数据库。"""

    async def commit(self) -> None:  # pragma: no cover - 不会被调到
        return None


class _FakeEmbedder:
    dim = _DIM
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * _DIM for _ in texts]


def test_agents_md_reaches_the_system_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    real_run_agent = agent_routes.run_agent

    def _spy(**kwargs: Any) -> AsyncIterator[Any]:
        captured["messages"] = kwargs["messages"]
        return real_run_agent(**kwargs)

    monkeypatch.setattr(agent_routes, "run_agent", _spy)
    monkeypatch.setattr(
        agents_md, "load_agents_md", lambda workspace: AgentsMd(text="项目规则：测试先行")
    )

    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    provider = MockProvider(settings=settings, content="好的。")
    client = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)
    ledger = UsageLedger()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: client
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    async def _session_override() -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    async def _hybrid(
        sess: object, vector: object, text: str, **kwargs: object
    ) -> list[object]:  # pragma: no cover - 本用例不调检索
        return []

    async def _reranker(
        query: str, hits: list[object], *, top_n: int
    ) -> object:  # pragma: no cover
        raise AssertionError("本用例不该调用重排")

    app.dependency_overrides[get_rag_session] = _session_override
    app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    app.dependency_overrides[get_reranker] = lambda: _reranker

    body = {"messages": [{"role": "user", "content": "在吗"}], "stream": True}
    with TestClient(app).stream("POST", "/v1/agent/chat", json=body) as resp:
        assert resp.status_code == 200
        lines = [line for line in resp.iter_lines() if line]
    assert lines[-1] == "data: [DONE]"

    messages = captured["messages"]
    assert messages[0]["role"] == "system"
    assert "项目规则：测试先行" in messages[0]["content"]
    # 用户消息还在，没被注入挤掉
    assert messages[-1] == {"role": "user", "content": "在吗"}
