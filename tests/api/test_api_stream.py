"""W2-D2：SSE 流式接口测试（FastAPI TestClient，不联网、不花钱）。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator

from fastapi.testclient import TestClient

from lab.api.chat_stream import SyncStream, stream_chat
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderError
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import StreamUsage, UsageCallback
from lab.providers.mock import MockProvider


class _FakeStreamClient:
    """鸭子类型假客户端：只实现流式端点用到的 `default_model` / `stream`。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(
        self,
        *,
        chunks: tuple[str, ...] = ("你", "好"),
        error: Exception | None = None,
        error_after: int | None = None,
        usage: Usage | None = None,
    ) -> None:
        self._chunks = chunks
        self._error = error
        self._error_after = error_after
        self.usage = usage
        self.last_messages: list[dict[str, str]] | None = None
        self.last_model: str | None = None

    def stream(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_usage: UsageCallback | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> Iterator[str]:
        assert isinstance(prompt, list)
        self.last_messages = prompt
        self.last_model = model
        if self._error is not None:
            raise self._error
        for index, chunk in enumerate(self._chunks):
            if self._error_after is not None and index == self._error_after:
                raise ProviderError("流到一半上游断了")
            yield chunk
        if self._error_after is not None and self._error_after >= len(self._chunks):
            raise ProviderError("流到一半上游断了")
        # 模拟上游收尾帧：只有正常走完才回传用量
        if on_usage is not None and self.usage is not None:
            on_usage(
                StreamUsage(
                    usage=self.usage,
                    model="deepseek/deepseek-flash",
                    provider="deepseek",
                    cost_usd=0.000123,
                )
            )


def _client_with(fake: object, ledger: UsageLedger | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: (
        ledger if ledger is not None else UsageLedger()
    )
    return TestClient(app)


def _sse_lines(client: TestClient, **payload: object) -> list[str]:
    """发流式请求，收集所有非空 SSE 行。"""
    body = {"messages": [{"role": "user", "content": "你好"}], "stream": True, **payload}
    with client.stream("POST", "/v1/chat/completions", json=body) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        return [line for line in resp.iter_lines() if line]


class _FakeRequest:
    """只实现 `_sse_stream` 用到的 `is_disconnected()`。"""

    def __init__(self, disconnect_after: int | None = None) -> None:
        self._calls = 0
        self._disconnect_after = disconnect_after

    async def is_disconnected(self) -> bool:
        self._calls += 1
        return self._disconnect_after is not None and self._calls > self._disconnect_after


class _TrackedIterator:
    """可观察 `close()` 是否被调用的同步迭代器。"""

    def __init__(self, chunks: tuple[str, ...]) -> None:
        self._chunks = iter(chunks)
        self.closed = False

    def __iter__(self) -> _TrackedIterator:
        return self

    def __next__(self) -> str:
        return next(self._chunks)

    def close(self) -> None:
        self.closed = True


class _SlowIterator(_TrackedIterator):
    """每取一块先睡一会儿，用来看心跳是否在等待期间发出来。"""

    def __init__(self, chunks: tuple[str, ...], delay: float = 0.05) -> None:
        super().__init__(chunks)
        self._delay = delay

    def __next__(self) -> str:
        time.sleep(self._delay)
        return super().__next__()


async def _collect(stream: AsyncIterator[str]) -> list[str]:
    return [line async for line in stream]


def test_stream_success_returns_sse_chunks() -> None:
    """成功路径：每块是 data: JSON，最后一块是 data: [DONE]。"""
    fake = _FakeStreamClient(chunks=("你", "好"))
    client = _client_with(fake)

    lines = _sse_lines(client)

    assert lines[-1] == "data: [DONE]"
    payloads = [json.loads(line.removeprefix("data: ")) for line in lines[:-1]]
    assert [p["choices"][0]["delta"]["content"] for p in payloads] == ["你", "好"]
    assert all(p["object"] == "chat.completion.chunk" for p in payloads)
    assert payloads[0]["id"].startswith("req-")
    assert payloads[0]["model"] == "deepseek-flash"
    assert fake.last_messages == [{"role": "user", "content": "你好"}]


def test_stream_with_real_client_and_mock_provider() -> None:
    """用真实 LLMClient + MockProvider 走完整链路，确认 API 没有绕开核心层。

    这一层同时验两件事：文本增量逐块到；收尾多出一帧带 usage 的用量帧
    （`choices` 为空），证明记账是从 provider 一路透传到 API 的。
    """
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    provider = MockProvider(settings=settings, content="你好")
    real_client = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)

    lines = _sse_lines(_client_with(real_client))

    payloads = [json.loads(line.removeprefix("data: ")) for line in lines[:-1]]
    text_payloads = [p for p in payloads if p["choices"]]
    usage_payloads = [p for p in payloads if not p["choices"]]

    assert [p["choices"][0]["delta"]["content"] for p in text_payloads] == ["你", "好"]
    assert text_payloads[0]["model"] == "mock-chat"
    assert len(usage_payloads) == 1
    assert usage_payloads[0]["usage"]["prompt_tokens"] == 5
    assert usage_payloads[0]["usage"]["completion_tokens"] == 3


def test_stream_error_before_first_chunk_returns_http_error() -> None:
    """第一个 chunk 之前失败：还没发响应头，应该返回真正的 502，而不是假 200。"""
    client = _client_with(_FakeStreamClient(error=ProviderError("上游不可用")))

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}], "stream": True},
    )

    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "provider_error"


def test_stream_error_midway_emits_sse_error_event() -> None:
    """流到一半失败：HTTP 状态码已经发出，只能用 SSE error 事件告知客户端。"""
    client = _client_with(_FakeStreamClient(chunks=("你",), error_after=1))

    lines = _sse_lines(client)

    assert lines[-1] == "data: [DONE]"
    error_payload = json.loads(lines[-2].removeprefix("data: "))
    assert error_payload["error"]["code"] == "provider_error"
    assert error_payload["error"]["message"] == "流到一半上游断了"


def test_stream_sends_keepalive_ping_while_waiting() -> None:
    """等待上游下一块超过阈值时，要发 `: ping` 注释帧，保持连接活着。"""
    iterator = _SlowIterator(("你", "好"), delay=0.05)
    stream = stream_chat(
        _FakeRequest(),
        SyncStream(iterator),
        "你",
        request_id="req-test",
        created=1,
        model="mock",
        keepalive_interval=0.01,
    )

    lines = asyncio.run(_collect(stream))

    assert ": ping\n\n" in lines
    assert lines[-1] == "data: [DONE]\n\n"
    assert iterator.closed is True


def test_stream_disconnect_stops_and_closes_upstream() -> None:
    """客户端在第二块之前断开：不再拉上游，并且关闭同步生成器。"""
    iterator = _TrackedIterator(("你", "好"))
    stream = stream_chat(
        _FakeRequest(disconnect_after=1),
        SyncStream(iterator),
        "你",
        request_id="req-test",
        created=1,
        model="mock",
        keepalive_interval=10.0,
    )

    lines = asyncio.run(_collect(stream))

    assert len(lines) == 1
    assert "你" in lines[0]
    assert iterator.closed is True


# ---------- 流式记账：最后一帧带 usage，并写进 /admin/usage ----------


def test_stream_emits_usage_frame_before_done() -> None:
    """收尾必须发一帧带 usage 的 chunk（choices 空），且顺序在 [DONE] 之前。"""
    fake = _FakeStreamClient(
        chunks=("你", "好"), usage=Usage(prompt_tokens=11, completion_tokens=7)
    )
    client = _client_with(fake)

    lines = _sse_lines(client)

    assert lines[-1] == "data: [DONE]"
    usage_payload = json.loads(lines[-2].removeprefix("data: "))
    assert usage_payload["choices"] == []
    assert usage_payload["usage"]["prompt_tokens"] == 11
    assert usage_payload["usage"]["completion_tokens"] == 7
    assert usage_payload["usage"]["total_tokens"] == 18
    assert usage_payload["usage"]["cost_usd"] == 0.000123


def test_stream_records_usage_to_ledger() -> None:
    """流式调用也要出现在 /admin/usage 里 —— 这是本次改动的核心诉求。"""
    fake = _FakeStreamClient(
        chunks=("你", "好"), usage=Usage(prompt_tokens=11, completion_tokens=7)
    )
    ledger = UsageLedger()
    client = _client_with(fake, ledger)

    lines = _sse_lines(client)
    usage = client.get("/admin/usage").json()

    request_id = json.loads(lines[0].removeprefix("data: "))["id"]
    assert usage["requests"] == 1
    assert usage["prompt_tokens"] == 11
    assert usage["completion_tokens"] == 7
    assert usage["total_tokens"] == 18
    assert usage["cost_usd"] == 0.000123
    assert usage["by_model"]["deepseek-flash"]["requests"] == 1
    # 账本里记的模型名不带 provider 前缀，和非流式保持一致
    assert usage["recent"][0]["request_id"] == request_id
    assert usage["recent"][0]["route"] == "/v1/chat/completions"


def test_stream_without_upstream_usage_records_nothing() -> None:
    """上游没给 usage 时：不发 usage 帧、也不记一行假账。"""
    fake = _FakeStreamClient(chunks=("你",), usage=None)
    ledger = UsageLedger()
    client = _client_with(fake, ledger)

    lines = _sse_lines(client)
    usage = client.get("/admin/usage").json()

    payloads = [json.loads(line.removeprefix("data: ")) for line in lines[:-1]]
    assert all(payload.get("usage") is None for payload in payloads)
    assert usage["requests"] == 0
    assert usage["recent"] == []


def test_stream_error_midway_records_nothing() -> None:
    """流到一半失败：已经吐出去的内容照常返回，但不记一行不完整的账。"""
    fake = _FakeStreamClient(chunks=("你",), error_after=1, usage=Usage(1, 1))
    ledger = UsageLedger()
    client = _client_with(fake, ledger)

    lines = _sse_lines(client)
    usage = client.get("/admin/usage").json()

    assert lines[-1] == "data: [DONE]"
    assert usage["requests"] == 0


async def test_close_while_waiting_for_upstream_chunk() -> None:
    import asyncio
    import threading

    reading = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def upstream() -> Iterator[str]:
        try:
            reading.set()
            release.wait(timeout=3)
            yield "late answer"
        finally:
            closed.set()

    stream = stream_chat(
        _FakeRequest(),
        SyncStream(upstream()),
        None,
        request_id="req-test",
        created=0,
        model="mock",
        keepalive_interval=0.02,
    )
    try:
        assert await anext(stream) == ": ping\n\n"
        assert await asyncio.to_thread(reading.wait, 2)
        await stream.aclose()
    finally:
        release.set()
    assert await asyncio.to_thread(closed.wait, 2)
