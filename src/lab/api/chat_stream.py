"""Bridge synchronous provider streams to async chat SSE."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Iterator
from typing import Any, Protocol

from anyio import CancelScope
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from lab.api.errors import error_body
from lab.api.schemas import UsageOut
from lab.api.sse import (
    KEEPALIVE_INTERVAL_S,
    chunk_payload,
    display_model,
    sse_data,
    usage_chunk_payload,
)
from lab.core.errors import AppError
from lab.core.usage import UsageLedger, UsageRecord
from lab.providers.base import StreamUsage


class _DisconnectCheck(Protocol):
    async def is_disconnected(self) -> bool: ...


def _next_or_none(iterator: Iterator[str]) -> str | None:
    """在线程池里取下一块；StopIteration 不能跨线程传播，所以换成 None 哨兵。"""
    try:
        return next(iterator)
    except StopIteration:
        return None


class SyncStream:
    """Own a synchronous stream and serialize reads and closure."""

    def __init__(self, iterator: Iterator[str]) -> None:
        self._iterator = iterator
        self._read: asyncio.Task[str | None] | None = None
        self._closed = False

    def start_read(self) -> asyncio.Task[str | None]:
        """Schedule one read. The consumer must shield the returned task."""
        assert not self._closed and (self._read is None or self._read.done())
        self._read = asyncio.create_task(run_in_threadpool(_next_or_none, self._iterator))
        return self._read

    def close(self) -> None:
        """Close once, deferring until any in-flight read returns."""
        if self._closed:
            return
        self._closed = True
        if self._read is not None:
            if not self._read.done():
                self._read.add_done_callback(self._finish_read)
                return
            self._finish_read(self._read)
            return
        self._close_iterator()

    def _finish_read(self, task: asyncio.Task[str | None]) -> None:
        if not task.cancelled():
            task.exception()
        self._close_iterator()

    def _close_iterator(self) -> None:
        close = getattr(self._iterator, "close", None)
        if callable(close):
            close()


class ClosingStreamingResponse(StreamingResponse):
    """Close the SSE generator and any prefetched upstream on response exit."""

    def __init__(
        self,
        content: AsyncGenerator[str, None],
        upstream: SyncStream | None,
        **kwargs: Any,
    ) -> None:
        super().__init__(content, **kwargs)
        self._content = content
        self._upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                with CancelScope(shield=True):
                    await self._content.aclose()
            finally:
                if self._upstream is not None:
                    self._upstream.close()


async def stream_chat(
    request: _DisconnectCheck,
    stream: SyncStream,
    first: str | None,
    *,
    request_id: str,
    created: int,
    model: str,
    keepalive_interval: float = KEEPALIVE_INTERVAL_S,
    usage_sink: list[StreamUsage] | None = None,
    ledger: UsageLedger | None = None,
    started_at: float | None = None,
    leading: list[dict[str, Any]] | None = None,
    route: str = "/v1/chat/completions",
) -> AsyncGenerator[str, None]:
    """把同步的 `LLMClient.stream()` 适配成 SSE 异步生成器。

    并发约束：`next()` 走线程池、每块检查 `is_disconnected()`、等待超时只发 `: ping`
    心跳（`shield` 保住上游读取）。`leading` 必须在正文之前发；用量帧只在流走完时发。
    """
    started = started_at if started_at is not None else time.perf_counter()
    try:
        for frame in leading or ():
            yield sse_data(frame)

        pending = first
        while True:
            if pending is not None:
                if await request.is_disconnected():
                    return
                yield sse_data(
                    chunk_payload(
                        request_id=request_id,
                        created=created,
                        model=model,
                        text=str(pending) or None,
                        reasoning=getattr(pending, "reasoning", "") or None,
                    )
                )

            # 取下一块可能很慢（上游在思考/排队），用可中断的等待包起来。
            next_task = stream.start_read()
            while True:
                try:
                    pending = await asyncio.wait_for(
                        asyncio.shield(next_task), timeout=keepalive_interval
                    )
                    break
                except TimeoutError:
                    # 只发 SSE 注释行，客户端会忽略；目的是让网关知道连接还活着。
                    if await request.is_disconnected():
                        return
                    yield ": ping\n\n"

            if pending is None:
                break

        # 收尾：先发 usage 帧再发 [DONE]，顺序反了客户端就提前收尾不读了。
        if usage_sink:
            stream_usage = usage_sink[-1]
            accounted_model = display_model(stream_usage.model)
            yield sse_data(
                usage_chunk_payload(
                    request_id=request_id,
                    created=created,
                    model=model,
                    usage=UsageOut(
                        prompt_tokens=stream_usage.usage.prompt_tokens,
                        completion_tokens=stream_usage.usage.completion_tokens,
                        total_tokens=stream_usage.usage.total_tokens,
                        cost_usd=stream_usage.cost_usd,
                    ),
                )
            )
            if ledger is not None:
                ledger.record(
                    UsageRecord(
                        request_id=request_id,
                        route=route,
                        model=accounted_model,
                        provider=stream_usage.provider,
                        prompt_tokens=stream_usage.usage.prompt_tokens,
                        completion_tokens=stream_usage.usage.completion_tokens,
                        cached_tokens=stream_usage.usage.cached_tokens,
                        cost_usd=stream_usage.cost_usd,
                        # 流式的"延迟"是首字到收尾的总时长，和非流式的单次调用对齐
                        latency_ms=int((time.perf_counter() - started) * 1000),
                    )
                )

        yield "data: [DONE]\n\n"
    except AppError as exc:
        # 响应头已发出，改不了状态码；流式错误只能用 SSE error 事件告诉客户端。
        yield sse_data(
            error_body(
                exc.code,
                exc.message,
                exc.detail,
                request_id=request_id,
            )
        )
        yield "data: [DONE]\n\n"
    finally:
        stream.close()
