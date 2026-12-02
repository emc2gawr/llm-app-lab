"""W8-B3：审批的 HTTP 层 —— 帧契约、答复端点、以及「断开不留单」。

这个文件盯的是**跨两个请求的时序**（SSE 流在等，答复从另一条连接进来）。

写法上有一个刻意的选择：**帧契约部分直接驱动 `_agent_sse` + 真 `run_agent`**，
不走 `TestClient.stream`。理由是 `TestClient` 的同步流背后只有一个阻塞 portal：
在 `iter_lines()` 的循环里再发一个 POST，会让「等答复的那个协程」和「送答复的
那个请求」抢同一个事件循环线程 —— 稍微写错就是挂到超时，而挂住的原因和被测
代码完全无关。这里用真 broker + 真事件流，答复就在同一个协程里插进去，
既确定又不会假死。

端点本身（鉴权、幂等、422）用真 `TestClient`，但**不涉及流**：直接往
`app.state.approval_broker` 里登记一张单，然后 POST 答复它。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.agent.approval import MAX_PENDING, ApprovalBroker
from lab.agent.loop import AgentEvent, run_agent
from lab.agent.tools import ToolRegistry, ToolResult
from lab.api.agent_routes import HEARTBEAT_INTERVAL_S, _agent_sse, _drive_run
from lab.api.agent_runs import AgentRun, AgentRunRegistry
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.api.schemas import ClientApprovalDecision
from lab.core.client import LLMClient
from lab.core.config import Settings, get_settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider

_DIM = 8


# ============================================================ 工装


class _NeverDisconnected:
    """只实现 `_agent_sse` 用到的 `is_disconnected()`。"""

    async def is_disconnected(self) -> bool:
        return False


class _FakeSession:
    async def commit(self) -> None:  # pragma: no cover - 本文件不碰数据库
        return None


class _FakeEmbedder:
    dim = _DIM
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * _DIM for _ in texts]


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _fastapi(client: TestClient) -> Any:
    """取回 `TestClient` 包着的那个 FastAPI 实例。

    `TestClient.app` 的静态类型是 `ASGIApp`（可能是 lifespan 可调用对象），
    mypy 因此认为它没有 `.state`。运行时它就是我们传给 `TestClient` 的那个
    FastAPI —— 这里 `cast` 一下，别在测试里为类型系统改运行结构。
    """
    return client.app


def _llm(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


def _registry(*, executed: list[dict[str, Any]] | None = None) -> ToolRegistry:
    """一个要审批的写工具 + 一个不用审批的读工具。"""
    calls = executed if executed is not None else []
    registry = ToolRegistry()

    @registry.tool(
        name="write_file",
        description="写文件。只能在用户设置的工作目录内。",
        kind="write",
        needs_approval=True,
    )
    async def write_file(path: str = "a.txt", content: str = "") -> ToolResult:
        calls.append({"path": path, "content": content})
        return ToolResult(content=f"已创建 {path}", data={"path": path})

    @registry.tool(name="calculate", description="算数。", kind="read")
    async def calculate(expression: str = "1+1") -> ToolResult:
        return ToolResult(content="2")

    return registry


def _write_provider() -> MockProvider:
    return MockProvider(
        settings=_settings(),
        content="好的，已经处理。",
        tool_call_rounds=[
            [
                ToolCall(
                    id="call-1", name="write_file", arguments='{"path": "a.txt", "content": "hi"}'
                )
            ]
        ],
    )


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
    task = asyncio.create_task(
        _drive_run(run, events, registry=registry, ledger=ledger, approvals=approvals)
    )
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


def _payload_of(chunk: str) -> dict[str, Any] | None:
    """从一帧（`id:` + `data:` 组合）里取 payload；`[DONE]` 与心跳返回 None。"""
    for part in chunk.splitlines():
        body = part.removeprefix("data: ")
        if body.startswith("{"):
            return json.loads(body)
    return None


async def _frames_until_done(
    *,
    broker: ApprovalBroker | None,
    provider: MockProvider,
    decision: str | None = "allowed-once",
    executed: list[dict[str, Any]] | None = None,
    approval_timeout_s: float = 5.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """跑一整轮 agent，把 SSE 帧按顺序收下来。

    `decision` 非 None 时，看到 `approval_request` 帧就立刻用这个决定答复；
    None 表示"没人答复"（用来测超时）。
    """
    calls = executed if executed is not None else []
    registry = _registry(executed=calls)
    events = run_agent(
        client=_llm(provider),
        registry=registry,
        messages=[{"role": "user", "content": "在工作目录里创建 a.txt"}],
        approvals=broker,
        approval_timeout_s=approval_timeout_s,
        max_steps=2,
    )
    frames: list[dict[str, Any]] = []
    run = AgentRun(request_id="req-test", created=1, model="mock-chat")
    run_registry = AgentRunRegistry()
    task = asyncio.create_task(
        _drive_run(run, events, registry=run_registry, ledger=None, approvals=broker)
    )
    try:
        async for chunk in _agent_sse(run=run, request=_NeverDisconnected(), interval=60.0):  # type: ignore[arg-type]
            if chunk == "data: [DONE]\n\n":
                frames.append({"type": "[DONE]"})
                continue
            frame = _payload_of(chunk)
            assert frame is not None, chunk
            frames.append(frame)
            if (
                frame.get("type") == "approval_request"
                and broker is not None
                and decision is not None
            ):
                broker.resolve(frame["approval_id"], decision)  # type: ignore[arg-type]
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    return frames, calls


def _app(client: LLMClient | None = None) -> tuple[TestClient, UsageLedger]:
    """造一个能跑 agent 的应用。

    **必须用 `with TestClient(app)`**：lifespan 只有进了上下文才跑，而
    `approval_broker` 正是在 lifespan 里建的。不用 `with` 的话端点是 503 ——
    一个很容易被"忘了加 with"制造出来的假绿（确实 503 了，但不是因为代码坏）。
    """
    llm = client or _llm(_write_provider())
    ledger = UsageLedger()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: llm
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    async def _session_override() -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    async def _hybrid(*_: object, **__: object) -> list[object]:  # pragma: no cover
        return []

    async def _reranker(*_: object, **__: object) -> object:  # pragma: no cover
        raise AssertionError("本文件不该调用重排")

    app.dependency_overrides[get_rag_session] = _session_override
    app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    app.dependency_overrides[get_reranker] = lambda: _reranker
    return TestClient(app), ledger


# ============================================================ 帧契约


def test_approval_frame_comes_after_tool_call_and_before_tool_result() -> None:
    """`approval_request` 的位置：`tool_call` 之后、`tool_result` 之前。

    位置错了前端就渲染不出卡片：在 `tool_call` 之前不知道"哪个调用要批准"；
    在 `tool_result` 之后就等于审批发生在执行之后 —— 用户点的是"追认"。
    """
    frames, _ = asyncio.run(_frames_until_done(broker=ApprovalBroker(), provider=_write_provider()))
    kinds = [frame.get("type") for frame in frames]

    assert "approval_request" in kinds
    approval_index = kinds.index("approval_request")
    assert kinds.index("tool_call") < approval_index
    assert kinds.index("tool_result") > approval_index


def test_approval_frame_identifies_the_call_but_copies_no_arguments() -> None:
    """审批帧带 `tool_call_id`，**不带可执行的参数副本**（DSH `refs/approval.md:53`）。

    两处各存一份参数就有漂移风险，而漂移的后果是「用户批准的是 A，执行的是 B」，
    没有任何症状，直到文件被写坏。所以断言这个字段**不存在** —— 有人"顺手加一个"
    就红。
    """
    frames, _ = asyncio.run(_frames_until_done(broker=ApprovalBroker(), provider=_write_provider()))
    frame = next(f for f in frames if f.get("type") == "approval_request")

    assert frame["tool_call_id"] == "call-1"
    assert frame["tool_name"] == "write_file"
    assert frame["approval_id"]
    assert "arguments" not in frame, "审批帧不该带参数副本"
    # preview 是给人看的摘要，可以有，而且要有内容
    assert "a.txt" in frame["preview"]


def test_tool_result_frame_carries_the_approval_outcome() -> None:
    """`tool_result` 要带 `approval`，UI 才能区分"用户拒绝"和"执行失败"。"""
    frames, calls = asyncio.run(
        _frames_until_done(broker=ApprovalBroker(), provider=_write_provider())
    )
    result = next(f for f in frames if f.get("type") == "tool_result")

    assert result["approval"] == "allowed-once"
    assert result["ok"] is True
    assert calls == [{"path": "a.txt", "content": "hi"}]


def test_rejection_shows_up_as_rejected_not_as_a_generic_failure() -> None:
    frames, calls = asyncio.run(
        _frames_until_done(broker=ApprovalBroker(), provider=_write_provider(), decision="rejected")
    )
    result = next(f for f in frames if f.get("type") == "tool_result")

    assert result["approval"] == "rejected"
    assert result["ok"] is False
    assert "拒绝" in (result["error"] or "")
    assert calls == [], "被拒之后工具一次都不该执行"


def test_a_read_only_turn_emits_no_approval_frame() -> None:
    """模型没调写工具时不能凭空发审批帧（前端会一直等它点）。"""
    provider = MockProvider(
        settings=_settings(),
        content="2",
        tool_call_rounds=[
            [ToolCall(id="call-1", name="calculate", arguments='{"expression": "1+1"}')]
        ],
    )
    frames, _ = asyncio.run(_frames_until_done(broker=ApprovalBroker(), provider=provider))

    assert not any(frame.get("type") == "approval_request" for frame in frames)
    result = next(f for f in frames if f.get("type") == "tool_result")
    assert result["approval"] is None


def test_timeout_is_reported_as_unavailable() -> None:
    """没人答复时 `approval` 是 `unavailable`，不是 `None`。

    `None` 的含义是"这个工具不需要审批"。混起来之后前端会把"审批超时"
    渲染成"普通工具执行完了"。
    """
    frames, calls = asyncio.run(
        _frames_until_done(
            broker=ApprovalBroker(),
            provider=_write_provider(),
            decision=None,
            approval_timeout_s=0.05,
        )
    )
    result = next(f for f in frames if f.get("type") == "tool_result")

    assert result["approval"] == "unavailable"
    assert result["ok"] is False
    assert calls == []


# ============================================================ 断开与泄漏


def test_abandoning_the_stream_withdraws_the_pending_approval() -> None:
    """前端在等审批时断开：那张单子必须被撤回。

    这里精确控制"读到审批帧就停"，模拟浏览器关掉页面。
    断言 `pending_count()` 归零 —— 不归零意味着用户之后再点「允许」不会有任何
    反应，因为等它的协程早就不在了。
    """
    broker = ApprovalBroker()

    async def scenario() -> int:
        registry = _registry()
        events = run_agent(
            client=_llm(_write_provider()),
            registry=registry,
            messages=[{"role": "user", "content": "写"}],
            approvals=broker,
            approval_timeout_s=30.0,
            max_steps=2,
        )
        async for event in events:
            if type(event).__name__ == "ApprovalRequested":
                break
        assert broker.pending_count() == 1
        await events.aclose()  # type: ignore[attr-defined]
        return broker.pending_count()

    assert asyncio.run(scenario()) == 0


def test_agent_sse_cleans_up_when_the_stream_ends_early() -> None:
    """SSE 层的 finally 也要撤回 —— 兜住"上游直接结束、没人答复"的路径。

    和上面那条守的是不同层次：上面是 `run_agent` 内部（`aclose` 让
    `CancelledError` 在 `await future` 处炸开），这条是 SSE 层自己收尾。
    """
    broker = ApprovalBroker()

    async def events() -> AsyncIterator[Any]:
        from lab.agent.loop import ApprovalRequested

        request_id, _future = broker.request(call_id="call-1")
        yield ApprovalRequested(
            step=1,
            call_id="call-1",
            request_id=request_id,
            name="write_file",
            preview="{}",
        )

    async def scenario() -> int:
        chunks = await _stream_lines(events(), _NeverDisconnected(), approvals=broker)
        assert any("approval_request" in chunk for chunk in chunks)
        return broker.pending_count()

    assert asyncio.run(scenario()) == 0


def test_sse_without_a_broker_still_works() -> None:
    """`approvals=None`（直接调 `_agent_sse` 的老用法）不能炸。"""

    async def events() -> AsyncIterator[Any]:
        from lab.agent.loop import AgentFinished, StepTrace

        yield AgentFinished(
            stop_reason="final",
            steps=(StepTrace(step=1, tokens=1, is_final=True),),
            total_tokens=1,
            total_cost_usd=0.0,
            content="好",
        )

    async def scenario() -> list[str]:
        return await _stream_lines(events(), _NeverDisconnected())

    chunks = asyncio.run(scenario())
    assert chunks[-1] == "data: [DONE]\n\n"


# ============================================================ 答复端点


def test_unknown_approval_id_is_not_an_error() -> None:
    """答复一个不存在的 id：200 + `applied: false`，不是 404。

    用户双击「允许一次」、或者页面重放了一次请求，都会走到这里。
    报错会让用户以为自己点错了、然后再点一次。
    """
    client, _ = _app()
    with client:
        response = client.post("/v1/agent/approvals/deadbeef", json={"decision": "allowed-once"})

    assert response.status_code == 200
    assert response.json() == {"applied": False, "approval_id": "deadbeef"}


def test_status_endpoint_reports_whether_a_card_is_still_waiting() -> None:
    """刷新页面后前端靠它恢复「还有一张卡等你点」，而不是静默丢掉这次审批。"""
    client, _ = _app()
    with client:
        broker: ApprovalBroker = _fastapi(client).state.approval_broker

        async def register() -> tuple[str, asyncio.Future[Any]]:
            return broker.request(call_id="call-7")

        request_id, _future = asyncio.run(register())

        waiting = client.get(f"/v1/agent/approvals/{request_id}")
        assert waiting.status_code == 200
        assert waiting.json() == {
            "approval_id": request_id,
            "pending": True,
            "tool_call_id": "call-7",
        }

        client.post(f"/v1/agent/approvals/{request_id}", json={"decision": "rejected"})

        settled = client.get(f"/v1/agent/approvals/{request_id}").json()
        assert settled == {"approval_id": request_id, "pending": False, "tool_call_id": None}


def test_status_of_an_unknown_id_is_settled() -> None:
    """不存在的单子返回 200 + `pending=false`：前端要把「迟了一步」和「接口坏了」分开处理。"""
    client, _ = _app()
    with client:
        response = client.get("/v1/agent/approvals/deadbeef")

    assert response.status_code == 200
    assert response.json() == {"approval_id": "deadbeef", "pending": False, "tool_call_id": None}


def test_list_endpoint_returns_what_a_refreshed_page_needs() -> None:
    """刷新页面后，列表端点要一次给出卡片需要的全部信息（工具名、参数摘要、对应哪次调用）。"""
    client, _ = _app()
    with client:
        broker: ApprovalBroker = _fastapi(client).state.approval_broker

        async def register() -> tuple[str, asyncio.Future[Any]]:
            return broker.request(
                call_id="call-7", step=2, tool_name="write_file", preview='{"path": "a.txt"}'
            )

        request_id, _future = asyncio.run(register())

        assert client.get("/v1/agent/approvals").json() == {
            "items": [
                {
                    "approval_id": request_id,
                    "step": 2,
                    "tool_call_id": "call-7",
                    "tool_name": "write_file",
                    "preview": '{"path": "a.txt"}',
                }
            ]
        }

        client.post(f"/v1/agent/approvals/{request_id}", json={"decision": "rejected"})

        assert client.get("/v1/agent/approvals").json() == {"items": []}


def test_answer_endpoint_delivers_the_decision_to_the_waiting_future() -> None:
    """端到端：POST 真的把决定送进了那张单子。

    这条是端点存在的唯一理由。单独测「返回 200」没有意义 —— 返回 200 但对
    future 什么都没做，用户看到的是"点了允许毫无反应"。

    写法上刻意分成两半：先在协程里登记一张单，再用**同步** `TestClient` 打
    端点（TestClient 自己管 portal，不能塞进正在跑的 loop 里），最后回协程
    里看 future 拿到了什么。
    """
    client, _ = _app()
    with client:
        broker: ApprovalBroker = _fastapi(client).state.approval_broker

        async def register() -> tuple[str, asyncio.Future[Any]]:
            return broker.request(call_id="call-1")

        request_id, future = asyncio.run(register())
        response = client.post(
            f"/v1/agent/approvals/{request_id}", json={"decision": "allowed-once"}
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"applied": True, "approval_id": request_id}

        # 那张单子的 future 已经带着决定完成了
        async def read() -> str:
            return await asyncio.wait_for(future, timeout=2.0)

        assert asyncio.run(read()) == "allowed-once"


def test_answer_endpoint_requires_the_token_when_one_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批端点和其它写接口一样要令牌。

    少了这一条，同局域网里任何人都能替用户批掉写操作 —— 而"批准"正是这个
    功能唯一的防线。注意 `get_settings()` 有 lru_cache：只在建 app 之前
    `setenv` 是不够的，必须 `cache_clear()`，否则这个用例会拿到 200 而假绿。
    """
    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()
    try:
        client, _ = _app()
        with client:
            response = client.post(
                "/v1/agent/approvals/deadbeef", json={"decision": "allowed-once"}
            )
        assert response.status_code == 401
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_endpoint_is_documented_in_openapi() -> None:
    client, _ = _app()
    with client:
        schema = client.get("/openapi.json").json()
    assert "/v1/agent/approvals/{approval_id}" in schema["paths"]
    assert "post" in schema["paths"]["/v1/agent/approvals/{approval_id}"]


@pytest.mark.parametrize(
    "decision", ["cancelled", "unavailable", "allow", "", "ALLOWED-ONCE", "allowed_once"]
)
def test_client_cannot_submit_a_server_only_decision(decision: str) -> None:
    """`cancelled` / `unavailable` 是服务端产生的结局，客户端不能指定。

    允许客户端提交它们，就等于允许它把"服务端内心异常"伪装成"用户的选择"，
    审计记录会说谎。非法值必须 422（pydantic 那层拦下）。
    """
    client, _ = _app()
    with client:
        response = client.post("/v1/agent/approvals/deadbeef", json={"decision": decision})
    assert response.status_code == 422


def test_client_decision_literal_matches_the_intended_set() -> None:
    """schema 的 `Literal` 只能有这两个值。

    两处各写一份一定会分叉：改了 broker 忘了 schema，客户端就能提交一个
    broker 会接受但审计不认的值。
    """
    assert set(ClientApprovalDecision.__args__) == {"allowed-once", "rejected"}  # type: ignore[attr-defined]


def test_answer_from_a_different_process_is_a_conflict() -> None:
    """多 worker：答复落到另一个进程时必须报 409，而不是安静地 `applied: false`。

    为什么这一条值得单独一个状态码：`applied: false` 的真实含义是「这单已经
    答复过了/过期了」，用户重试也没用但是对的。而跨进程找不到单子是**部署
    配错了**，用户重试一百次都不会成功，前端需要据此显示一句能照做的提示。

    id 用 `0` 当 pid 而不是 `os.getpid()`：同 pid 的那一支是「我自己发过、
    已答复」，必须仍是 200。
    """
    client, _ = _app()
    with client:
        response = client.post(
            "/v1/agent/approvals/0123456789abcdef0123456789abcdef-0",
            json={"decision": "allowed-once"},
        )

    assert response.status_code == 409
    detail = response.json()["detail"]
    # 提示里要有两边 pid 和「单 worker」这个可执行结论。
    assert "0" in detail
    assert "多 worker" in detail
    assert "单 worker" in detail


def test_answer_from_the_same_process_stays_a_silent_200() -> None:
    """同一个进程、但单子已经答复过：仍然是 200 + `applied: false`。

    这条是上一条的对照组 —— 把「多 worker」和「双击」分开，否则一改就把
    重复答复也一起判成 409，用户双击两下就开始看到报错。
    """
    import os

    client, _ = _app()
    request_id = f"0123456789abcdef0123456789abcdef-{os.getpid()}"
    with client:
        for _ in range(2):
            response = client.post(
                f"/v1/agent/approvals/{request_id}", json={"decision": "allowed-once"}
            )
            assert response.status_code == 200
            assert response.json() == {"applied": False, "approval_id": request_id}


def test_lifespan_exposes_one_broker_and_reuses_it() -> None:
    """`app.state.approval_broker` 在 lifespan 期间稳定存在、且只有一份。

    每请求新建一个的话，答复从另一条连接进来时永远找不到那张单子 ——
    症状是"点了允许完全没反应"，而且没有任何报错。
    """
    client, _ = _app()
    with client:
        app = _fastapi(client)
        first = app.state.approval_broker
        assert isinstance(first, ApprovalBroker)
        client.get("/healthz")
        assert app.state.approval_broker is first


def test_two_apps_have_separate_brokers() -> None:
    """两个 app 实例的登记处互不干扰（测试之间不会串号）。"""
    first, _ = _app()
    second, _ = _app()
    with first, second:
        assert _fastapi(first).state.approval_broker is not _fastapi(second).state.approval_broker


def test_answering_from_a_second_thread_is_safe() -> None:
    """答复可以从另一个线程进来（真实场景就是另一条 HTTP 连接）。

    `threading.Lock` 而不是 `asyncio.Lock` 的理由在这里：登记和取出之间没有
    await 点，但可能来自不同线程。
    """

    async def scenario() -> str:
        broker = ApprovalBroker()
        request_id, future = broker.request(call_id="call-1")
        done = threading.Event()

        def answer() -> None:
            assert broker.resolve(request_id, "allowed-once") is True
            done.set()

        thread = threading.Thread(target=answer)
        thread.start()
        outcome = await asyncio.wait_for(future, timeout=2.0)
        thread.join(timeout=2.0)
        assert done.is_set()
        return outcome

    assert asyncio.run(scenario()) == "allowed-once"


def test_shutdown_cancels_pending_approvals() -> None:
    """应用关停时，还在等审批的协程要拿到结局，不能被硬杀。

    不处理的话 uvicorn 会等到超时再强制终止，日志里出现一堆
    "task was destroyed but it is pending" —— 看起来像关停逻辑坏了。
    """

    async def scenario() -> str:
        broker = ApprovalBroker()
        _request_id, future = broker.request(call_id="call-1")
        broker.cancel_all()
        return await asyncio.wait_for(future, timeout=1.0)

    assert asyncio.run(scenario()) == "cancelled"


def test_broker_full_does_not_turn_into_a_500() -> None:
    """待审积压不该变成 500。

    满员时这次写操作按拒绝处理（模型收到可读文案），而不是让整轮对话崩。

    注意 `request()` 里要 `asyncio.get_running_loop()`，所以**塞满也得在协程里做** ——
    在同步测试体里直接调它会抛 `RuntimeError: no running event loop`，
    而那和被测代码的行为完全无关。
    """

    async def scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        broker = ApprovalBroker()
        filler = [broker.request(call_id=f"filler-{i}") for i in range(MAX_PENDING)]
        try:
            return await _frames_until_done(
                broker=broker, provider=_write_provider(), approval_timeout_s=0.05
            )
        finally:
            for request_id, _future in filler:
                broker.cancel(request_id)

    frames, calls = asyncio.run(scenario())

    result = next(frame for frame in frames if frame.get("type") == "tool_result")
    assert result["ok"] is False
    assert result["approval"] == "unavailable"
    assert calls == [], "满员时不能偷偷放行"
