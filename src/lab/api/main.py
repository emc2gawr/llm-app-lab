"""W2-D1：FastAPI 应用骨架 + 非流式聊天接口。

为什么用 `create_app()` 工厂函数，而不是在模块顶层直接 `app = FastAPI()`？
1. 测试可以创建多个互不影响的 app 实例（配合 `dependency_overrides` 换假客户端）；
2. 以后要按环境注入不同配置（dev/prod）时，只改工厂的参数；
3. uvicorn 仍可用 `lab.api.main:app` 启动（模块末尾保留一个默认实例）。

本模块路由：
- `GET /healthz`：存活探针
- `POST /v1/chat/completions`：OpenAI 兼容的非流式对话（D2 再加 stream=true）
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import FastAPI

from lab.api.deps import ClientDep
from lab.api.errors import StreamNotImplementedError, register_exception_handlers
from lab.api.schemas import (
    AssistantMessage,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    UsageOut,
)

APP_NAME = "llm-app-lab"
APP_VERSION = "0.2.0"


def _new_request_id() -> str:
    """请求 ID：先用 uuid；D4 会改成中间件统一生成并回传响应头。"""
    return f"req-{uuid.uuid4().hex[:12]}"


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
        response_model=ChatCompletionResponse,
        tags=["chat"],
        summary="非流式对话",
    )
    def chat_completions(
        payload: ChatCompletionRequest, client: ClientDep
    ) -> ChatCompletionResponse:
        """OpenAI 兼容入口：Pydantic 校验 → LLMClient.complete → 统一响应。

        说明：W2 只接一个 deployment，`payload.model` 保留作 OpenAI 兼容字段；
        真正的模型路由在 W3 多模型时接入。
        """
        if payload.stream:
            raise StreamNotImplementedError(
                "stream=true 尚未实现",
                detail="SSE 流式将在 W2-D2 提供",
            )

        # Pydantic 模型 -> 核心层需要的 list[dict[str, str]]
        messages = [m.model_dump() for m in payload.messages]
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

    return app


# uvicorn 的入口：`uv run uvicorn lab.api.main:app --reload`
app = create_app()
