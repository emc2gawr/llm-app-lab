"""W7-D4：`POST /v1/agent/chat` 的帧契约与心跳机制。

三个用例，每个都盯一处「错了会静默出错」的地方：

1. `_with_heartbeat` 超时时**只发心跳、不取消上游**。用 `wait_for` 写错了不会报错，
   只会在真机上表现为「模型慢一点，这一轮 token 花了但答案丢了」。
2. `_agent_sse` 的帧顺序与记账。错一帧位置（比如 usage 帧发在 `[DONE]` 之后）
   前端只是少拿一个数字，测试不钉住就没人发现。
3. 端到端跑一遍脚本化工具轮，确认路由能起来、7 个工具都塞进去了、账本按
   「每次模型调用一条」记到了 `/v1/agent/chat` 名下。

全程不联网、不连库：模型用 `MockProvider(tool_call_rounds=...)`，
RAG 四个依赖用 `dependency_overrides` 换掉（照 `test_api_rag_rerank.py` 的写法）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

from fastapi.testclient import TestClient

from lab.agent.approval import ApprovalBroker
from lab.agent.loop import (
    AgentEvent,
    AgentFinished,
    StepStarted,
    StepTrace,
    TextDelta,
    ToolCallRequested,
    ToolExecuted,
    UsageReported,
)
from lab.api.agent_routes import (
    HEARTBEAT_INTERVAL_S,
    _agent_sse,
    _get_chunk_context,
    _search_knowledge,
    _translate_run,
)
from lab.api.agent_runs import AgentRun, AgentRunRegistry
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider
from lab.rag.rerank.pipeline import RerankOutcome
from lab.rag.search import SearchHit

_DIM = 8


class _NeverDisconnected:
    """只实现 `_agent_sse` 用到的 `is_disconnected()`。"""

    async def is_disconnected(self) -> bool:
        return False


class _FakeSession:
    """`get_rag_session` 的替身：本文件的工具调用不会碰数据库，够用即可。"""

    async def commit(self) -> None:  # pragma: no cover - 不会被调到
        return None


class _FakeEmbedder:
    """满足 `Embedder` 协议的最小实现；脚本化工具轮不会走到向量化。"""

    dim = _DIM
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * _DIM for _ in texts]


async def _stream_lines(
    events: AsyncIterator[AgentEvent],
    request: Any,
    *,
    request_id: str = "req-test",
    created: int = 1,
    model: str = "mock-chat",
    ledger: UsageLedger | None = None,
    approvals: ApprovalBroker | None = None,
    interval: float = HEARTBEAT_INTERVAL_S,
) -> list[str]:
    """起一个内联 run，收完订阅端写出的所有行（等价于旧版直接驱动 `_agent_sse`）。"""
    run = AgentRun(request_id=request_id, created=created, model=model)
    registry = AgentRunRegistry()
    task = registry.start(run, _translate_run(run, events, ledger=ledger, approvals=approvals))
    lines: list[str] = []
    try:
        async for line in _agent_sse(run=run, request=request, interval=interval):
            lines.append(line)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    return lines


def _payloads(lines: list[str]) -> list[dict[str, Any]]:
    """从 `id:` + `data:` 的组合帧里取 payload；心跳与 `[DONE]` 不算。"""
    payloads: list[dict[str, Any]] = []
    for line in lines:
        for part in line.splitlines():
            body = part.removeprefix("data: ")
            if body.startswith("{"):
                payloads.append(json.loads(body))
    return payloads


async def test_heartbeat_events_are_delivered_despite_slow_steps() -> None:
    """run 与订阅解耦后：慢步骤期间照样发心跳，事件一个不少。"""
    produced: list[str] = []

    async def _slow() -> AsyncIterator[AgentEvent]:
        await asyncio.sleep(0.12)  # 比 interval 长，必然先撞一次超时
        produced.append("first")
        yield TextDelta(text="first")
        await asyncio.sleep(0.12)
        produced.append("second")
        yield TextDelta(text="second")

    lines = await _stream_lines(_slow(), _NeverDisconnected(), interval=0.02)
    texts = [
        payload["choices"][0]["delta"].get("content")
        for payload in _payloads(lines)
        if payload.get("choices")
    ]
    assert texts == ["first", "second"]
    assert sum(1 for line in lines if ": ping" in line) >= 1
    assert produced == ["first", "second"]


async def test_agent_sse_emits_tool_frames_and_records_usage_per_call() -> None:
    """帧类型与顺序、以及「每次模型调用一条 UsageRecord」的记账策略。"""
    ledger = UsageLedger()

    async def _events() -> AsyncIterator[AgentEvent]:
        yield StepStarted(step=1)
        yield UsageReported(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            cost_usd=0.00001,
            model="mock-chat",
            provider="mock",
            cached_tokens=2,
            latency_ms=120,
        )
        yield ToolCallRequested(
            step=1, call_id="call-1", name="calculate", arguments='{"expression": "1+1"}'
        )
        yield ToolExecuted(
            step=1,
            call_id="call-1",
            name="calculate",
            ok=True,
            content="1+1 = 2",
            error=None,
            duration_ms=1.5,
            data={"tool": "calculate", "expression": "1+1"},
        )
        yield TextDelta(text="答案是 2")
        yield AgentFinished(
            stop_reason="final",
            steps=(StepTrace(step=1, tokens=15, is_final=True),),
            total_tokens=15,
            total_cost_usd=0.00001,
            content="答案是 2",
        )

    lines = await _stream_lines(_events(), _NeverDisconnected(), ledger=ledger, interval=60.0)

    assert lines[-1] == "data: [DONE]\n\n"
    payloads = _payloads(lines)
    # 正文帧沿用 OpenAI 协议（没有 type 键），工具帧靠 type 区分
    assert [p.get("type") for p in payloads] == [
        "step_started",
        "usage",
        "tool_call",
        "tool_result",
        None,  # 正文 chunk
        "agent_finished",
        None,  # 收尾 usage chunk（choices 为空）
    ]
    assert payloads[2]["tool_call_id"] == "call-1"
    assert payloads[2]["arguments"] == '{"expression": "1+1"}'
    # `data` 必须原样走到帧上：前端的待办面板只认这个字段（它不解析中文正文）。
    assert payloads[3]["data"] == {"tool": "calculate", "expression": "1+1"}
    assert payloads[4]["choices"][0]["delta"]["content"] == "答案是 2"
    # 收尾用量帧在 [DONE] 之前，且是累计值
    assert payloads[6]["choices"] == []
    assert payloads[6]["usage"]["prompt_tokens"] == 10
    assert payloads[6]["usage"]["total_tokens"] == 15

    # 记账：一次模型调用一条，route 固定 /v1/agent/chat
    snapshot = ledger.snapshot(recent=5)
    assert snapshot["requests"] == 1
    assert snapshot["recent"][0]["route"] == "/v1/agent/chat"
    assert snapshot["recent"][0]["cached_tokens"] == 2
    assert snapshot["recent"][0]["latency_ms"] == 120


def _sse_query(client: TestClient) -> Iterator[str]:
    """发一次 Agent 请求，逐行吐出 SSE。"""
    body = {"messages": [{"role": "user", "content": "1+1 等于多少"}], "stream": True}
    with client.stream("POST", "/v1/agent/chat", json=body) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        yield from (line for line in resp.iter_lines() if line)


def test_agent_chat_runs_scripted_tool_round() -> None:
    """端到端：脚本化工具轮能穿过整条链路，且账本记两次模型调用。

    `MockProvider` 第一轮返回 `calculate` 的 tool_call、第二轮返回最终回答，
    正好走完「决策轮非流式 → 工具执行 → 最终轮直接把 content 当答案」这条路径。
    """
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    provider = MockProvider(
        settings=settings,
        content="1+1 等于 2。",
        tool_call_rounds=[
            [ToolCall(id="call-1", name="calculate", arguments='{"expression": "1+1"}')]
        ],
    )
    real_client = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)

    ledger = UsageLedger()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: real_client
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    session = _FakeSession()

    async def _session_override() -> AsyncIterator[_FakeSession]:
        yield session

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

    lines = list(_sse_query(TestClient(app)))

    assert lines[-1] == "data: [DONE]"
    payloads = _payloads(lines)
    types = [p.get("type") for p in payloads]
    assert "tool_call" in types
    assert "tool_result" in types
    assert "agent_finished" in types
    # 最后一帧是收尾的累计用量（`choices` 为空），在 `[DONE]` 之前
    assert types[-1] is None
    assert payloads[-1]["choices"] == []
    # 正文
    # 工具帧没有 `choices` 键（不是 OpenAI 协议的一部分），所以用 get
    text = "".join(p["choices"][0]["delta"]["content"] for p in payloads if p.get("choices"))
    assert "2" in text
    # 两轮模型调用 → 两条账本记录，都挂在 /v1/agent/chat 名下
    snapshot = ledger.snapshot(recent=5)
    assert snapshot["requests"] == 2
    assert {record["route"] for record in snapshot["recent"]} == {"/v1/agent/chat"}


# --------------------------------------------------- 两个 RAG 工具的实现细节


def _hit(chunk_id: int, *, page: int = 3, content: str = "核心 CPI 同比上涨 0.7%") -> SearchHit:
    """造一条粗排结果；`distance` 换算成 `score = 1 - distance`。"""
    return SearchHit(
        chunk_id=chunk_id,
        document_id=uuid.uuid4(),
        filename="宏观月报-2026Q1.pdf",
        doc_type="pdf",
        page=page,
        section="物价",
        kind="text",
        content=content,
        distance=0.2,
    )


async def test_search_knowledge_bm25_skips_embedding_and_surfaces_rerank_fallback() -> None:
    """`bm25` 模式不该走向量；精排降级必须从 `data` 里透出来。

    这两处错了都不会抛异常：
    - `bm25` 也去 embed → 没配 embedding 的环境整个工具不可用，日志里只有一次多余的网络调用；
    - 精排降级被吞掉 → 用户看到"答案质量下降"，我们却以为是模型问题。
    """
    calls: dict[str, object] = {}

    class _ExplodingEmbedder(_FakeEmbedder):
        async def embed(self, texts: Sequence[str]) -> list[list[float]]:
            raise AssertionError("bm25 模式不该调 embedder")

    @contextlib.asynccontextmanager
    async def open_session() -> AsyncIterator[Any]:
        calls["session"] = "open"
        try:
            yield _FakeSession()
        finally:
            calls["session"] = "closed"

    async def _hybrid(
        sess: object, vector: object, text: str, *, top_k: int, mode: str, rrf_k: int
    ) -> list[SearchHit]:
        assert calls["session"] == "open"
        calls["vector"] = vector
        calls["mode"] = mode
        calls["top_k"] = top_k
        return [_hit(11), _hit(12, page=5)]

    async def _reranker(query: str, hits: list[SearchHit], *, top_n: int) -> RerankOutcome:
        assert calls["session"] == "closed"
        # 模拟"没配凭据"的静默降级：hits 原样返回，applied=False 且有 reason
        return RerankOutcome(
            hits=list(hits)[:top_n],
            applied=False,
            candidates=len(hits),
            took_ms=0.0,
            tokens=0,
            overlap=1.0,
            reason="没有配置重排凭据",
        )

    result = await _search_knowledge(
        "核心 CPI",
        "bm25",
        2,
        open_session=open_session,
        embedder=_ExplodingEmbedder(),
        hybrid_searcher=_hybrid,
        reranker=_reranker,
    )

    assert result.ok is True
    # 不 embed → 传进去的是空向量
    assert calls["vector"] == []
    assert calls["mode"] == "bm25"
    assert result.data is not None
    assert result.data["count"] == 2
    assert result.data["applied_rerank"] is False
    assert result.data["rerank_reason"] == "没有配置重排凭据"
    # 拼给模型的是「文件名 + 页码 + 正文前 400 字」
    assert "[1] 宏观月报-2026Q1.pdf 第 3 页" in result.content
    assert "0.7%" in result.content


async def test_get_chunk_context_reports_missing_anchor_separately() -> None:
    """锚点不存在 与 附近为空 是两种错误，不能都回"查不到"。"""

    class _EmptySession:
        def __init__(self) -> None:
            self.queries = 0

        async def execute(self, stmt: object) -> object:
            self.queries += 1

            class _Result:
                def first(self) -> None:
                    return None

                def all(self) -> list[object]:
                    return []

            return _Result()

    session = _EmptySession()

    @contextlib.asynccontextmanager
    async def open_session() -> AsyncIterator[Any]:
        yield session

    result = await _get_chunk_context(999, 1, open_session=open_session)

    assert result.ok is False
    assert "不存在" in (result.error or "")
    # 第一次查询没命中就该收手，不该再查一次区间
    assert session.queries == 1
