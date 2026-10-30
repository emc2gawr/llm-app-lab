"""W2-D1/D2：FastAPI 应用骨架、非流式聊天、SSE 流式聊天。

为什么用 `create_app()` 工厂函数，而不是在模块顶层直接 `app = FastAPI()`？
1. 测试可以创建多个互不影响的 app 实例（配合 `dependency_overrides` 换假客户端）；
2. 以后要按环境注入不同配置（dev/prod）时，只改工厂的参数；
3. uvicorn 仍可用 `lab.api.main:app` 启动（模块末尾保留一个默认实例）。

本模块路由：
- `GET /healthz`：存活探针
- `POST /v1/chat/completions`：OpenAI 兼容对话；`stream=false` 返回 JSON，
  `stream=true` 返回 `text/event-stream`（SSE）
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from lab.api.deps import ClientDep
from lab.api.errors import error_body, register_exception_handlers
from lab.api.schemas import (
    AssistantMessage,
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ChunkChoice,
    DeltaMessage,
    UsageOut,
)
from lab.core.errors import AppError

APP_NAME = "llm-app-lab"
APP_VERSION = "0.2.0"


def _new_request_id() -> str:
    """请求 ID：先用 uuid；D4 会改成中间件统一生成并回传响应头。"""
    return f"req-{uuid.uuid4().hex[:12]}"


def _display_model(requested_model: str) -> str:
    """把 `deepseek/deepseek-flash` 变成 OpenAI 风格的 `deepseek-flash`。"""
    return requested_model.split("/", 1)[1] if "/" in requested_model else requested_model


def _next_or_none(iterator: Iterator[str]) -> str | None:
    """在线程池里取下一块；StopIteration 不能跨线程传播，所以换成 None 哨兵。"""
    try:
        return next(iterator)
    except StopIteration:
        return None


def _close_iterator(iterator: Iterator[str]) -> None:
    """显式关闭生成器，让底层 httpx 连接尽快释放。"""
    close = getattr(iterator, "close", None)
    if callable(close):
        close()


def _sse_data(payload: dict[str, Any]) -> str:
    """按 SSE 协议拼一帧：`data: <json>\\n\\n`（空行是帧结束符）。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _chunk_payload(
    *, request_id: str, created: int, model: str, text: str
) -> dict[str, Any]:
    """构造 OpenAI 兼容的 `chat.completion.chunk`。"""
    chunk = ChatCompletionChunk(
        id=request_id,
        created=created,
        model=model,
        choices=[ChunkChoice(delta=DeltaMessage(content=text))],
    )
    return chunk.model_dump()


async def _sse_stream(
    request: Request,
    iterator: Iterator[str],
    first: str | None,
    *,
    request_id: str,
    created: int,
    model: str,
) -> AsyncIterator[str]:
    """把同步的 `LLMClient.stream()` 适配成 SSE 异步生成器。

    两个关键点：
    1. 同步迭代器在线程池里 `next()`，不能阻塞事件循环；
    2. `request.is_disconnected()` 每块检查一次，客户端走了就停止拉上游，避免白花钱。
    """
    try:
        pending = first
        while pending is not None:
            if await request.is_disconnected():
                return
            yield _sse_data(
                _chunk_payload(
                    request_id=request_id,
                    created=created,
                    model=model,
                    text=pending,
                )
            )
            pending = await run_in_threadpool(_next_or_none, iterator)
        yield "data: [DONE]\n\n"
    except AppError as exc:
        # 响应头已经发出，改不了 HTTP 状态码了；只能发一个 SSE error 事件。
        # 这是和普通接口最大的区别：流式错误必须用“流内协议”告诉客户端。
        yield _sse_data(error_body(exc.code, exc.message, exc.detail))
        yield "data: [DONE]\n\n"
    finally:
        _close_iterator(iterator)


def create_app() -> FastAPI:
    """创建 FastAPI 应用：W2 的路由会逐步注册到这个工厂里。"""
    app = FastAPI(
        title="llm-app-lab API",
        version=APP_VERSION,
        description="把 W1 的 LLMClient 包成 HTTP 服务：非流式 / SSE 流式 / 结构化输出。",
    )
    register_exception_handlers(app)

    @app.get("/healthz", tags=["ops"], summary="健康检查")
    def healthz() -> dict[str, Any]:
        """给负载均衡 / 容器探针用：只证明进程活着，不检查上游模型。

        注意：健康检查故意不调用 LLM——否则上游一抖动，K8s 会把整个 Pod 重启。
        """
        return {"status": "ok", "service": APP_NAME, "version": APP_VERSION}

    @app.post(
        "/v1/chat/completions",
        response_model=None,
        tags=["chat"],
        summary="对话（非流式 / SSE 流式）",
        responses={
            200: {
                "description": "非流式返回 JSON；stream=true 时返回 text/event-stream 分块"
            }
        },
    )
    async def chat_completions(
        payload: ChatCompletionRequest, request: Request, client: ClientDep
    ) -> ChatCompletionResponse | StreamingResponse:
        """OpenAI 兼容入口：Pydantic 校验 → LLMClient → 统一响应。

        `stream=false` 走 `client.complete()`；
        `stream=true` 走 `client.stream()`，再包装成 SSE。
        """
        # Pydantic 模型 -> 核心层需要的 list[dict[str, str]]
        messages = [m.model_dump() for m in payload.messages]

        if not payload.stream:
            result = client.complete(
                messages,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
            )
            return ChatCompletionResponse(
                id=_new_request_id(),
                created=int(time.time()),
                model=result.model,
                provider=result.provider,
                choices=[Choice(message=AssistantMessage(content=result.content))],
                usage=UsageOut(
                    prompt_tokens=result.usage.prompt_tokens,
                    completion_tokens=result.usage.completion_tokens,
                    total_tokens=result.usage.total_tokens,
                    cost_usd=result.cost_usd,
                ),
            )

        # 流式：先预取第一个 chunk，再决定 HTTP 状态码。
        # 如果上游在第一个 chunk 之前就失败，这里抛出的 AppError 还能被全局异常
        # 处理器映射成 502/504；一旦 StreamingResponse 开始发送，状态码就固定成
        # 200 了，只能发 SSE error 事件。
        iterator = client.stream(
            messages,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
        )
        try:
            first = await run_in_threadpool(_next_or_none, iterator)
        except BaseException:
            _close_iterator(iterator)
            raise

        return StreamingResponse(
            _sse_stream(
                request,
                iterator,
                first,
                request_id=_new_request_id(),
                created=int(time.time()),
                model=_display_model(payload.model or client.default_model),
            ),
            media_type="text/event-stream",
            headers={
                # 关闭代理/浏览器缓存，避免把流式响应缓存成完整文件
                "Cache-Control": "no-cache",
                # Nginx 默认会缓冲响应；这个头让它逐块转发（生产部署时很关键）
                "X-Accel-Buffering": "no",
            },
        )

    return app


# uvicorn 的入口：`uv run uvicorn lab.api.main:app --reload`
app = create_app()
