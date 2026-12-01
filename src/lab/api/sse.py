"""SSE 帧拼装纯函数。

帧格式沿用 OpenAI 的 `chat.completion.chunk`；工具事件是额外的 `{"type": "tool_call"}` 帧，正文仍走 `delta.content`。
"""

from __future__ import annotations

import json
from typing import Any, Final

from lab.api.schemas import ChatCompletionChunk, ChunkChoice, DeltaMessage, UsageOut

#: 心跳间隔：网关一般 60s 掐空闲连接，15s 留余量。
KEEPALIVE_INTERVAL_S: Final[float] = 15.0

#: SSE 注释行：客户端按规范必须忽略 `:` 开头的行，既能保活又不干扰解析器。
PING_FRAME: Final[str] = ": ping\n\n"


def sse_data(payload: dict[str, Any]) -> str:
    """按 SSE 协议拼一帧：`data: <json>\\n\\n`（空行是帧结束符）。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def chunk_payload(
    *,
    request_id: str,
    created: int,
    model: str,
    text: str | None = None,
    reasoning: str | None = None,
) -> dict[str, Any]:
    """构造 `chat.completion.chunk`：一段正文，或一段思考（`delta.reasoning_content`）。

    两个参数互斥，一次调用只带一种。
    """
    delta = DeltaMessage(content=text, reasoning_content=reasoning)
    chunk = ChatCompletionChunk(
        id=request_id,
        created=created,
        model=model,
        choices=[ChunkChoice(delta=delta)],
    )
    payload = chunk.model_dump()
    # 不要把 `null` 发出去：老客户端会把它当空串，思考帧被渲染成空行。
    payload["choices"][0]["delta"] = {
        key: value for key, value in payload["choices"][0]["delta"].items() if value is not None
    }
    return payload


def usage_chunk_payload(
    *, request_id: str, created: int, model: str, usage: UsageOut
) -> dict[str, Any]:
    """构造带 usage 的收尾帧：`choices` 为空数组，只有 `usage`，发在 `[DONE]` 之前。"""
    chunk = ChatCompletionChunk(
        id=request_id,
        created=created,
        model=model,
        choices=[],
        usage=usage,
    )
    return chunk.model_dump()


def display_model(requested_model: str) -> str:
    """把 `acme/gpt-4o-mini` 变成 `gpt-4o-mini`：对外展示与账本都按裸名查。"""
    return requested_model.split("/", 1)[1] if "/" in requested_model else requested_model


__all__ = [
    "KEEPALIVE_INTERVAL_S",
    "PING_FRAME",
    "chunk_payload",
    "display_model",
    "sse_data",
    "usage_chunk_payload",
]
