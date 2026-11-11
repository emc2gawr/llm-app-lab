"""SSE 输出的纯拼装函数。

拆出来的理由：`/v1/chat/completions`（`main.py`）与 `/v1/agent/chat`
（`agent_routes.py`）都要拼同样的帧，而路由模块不能反向 import `main.py`
（`create_app` 里调 `register_*_routes`，会成环）。这个模块只有几个纯函数，
谁都能 import，也不持有状态。

帧格式沿用 OpenAI 的 `chat.completion.chunk`：Agent 的工具事件是**额外**的
`{"type": "tool_call"}` 帧，正文仍然走 `choices[].delta.content`。这样只认
OpenAI 协议的老客户端（比如 W6 那版对话页）在接上 `/v1/agent/chat` 时依然能
看到逐字输出，只是看不到工具轨迹 —— 属于**降级但不坏**，而不是整条流解析失败。
"""

from __future__ import annotations

import json
from typing import Any, Final

from lab.api.schemas import ChatCompletionChunk, ChunkChoice, DeltaMessage, UsageOut

#: 心跳间隔。网关（Nginx / Cloudflare）一般 60s 掐空闲连接，15s 留足余量。
KEEPALIVE_INTERVAL_S: Final[float] = 15.0

#: SSE 注释行。客户端按规范必须忽略以 `:` 开头的行，所以它既能保活又不会
#: 干扰任何解析器（本仓前端在 `api.ts` 里显式跳过）。
PING_FRAME: Final[str] = ": ping\n\n"


def sse_data(payload: dict[str, Any]) -> str:
    """按 SSE 协议拼一帧：`data: <json>\\n\\n`（空行是帧结束符）。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def chunk_payload(*, request_id: str, created: int, model: str, text: str) -> dict[str, Any]:
    """构造 OpenAI 兼容的 `chat.completion.chunk`（带一段正文增量）。"""
    chunk = ChatCompletionChunk(
        id=request_id,
        created=created,
        model=model,
        choices=[ChunkChoice(delta=DeltaMessage(content=text))],
    )
    return chunk.model_dump()


def usage_chunk_payload(
    *, request_id: str, created: int, model: str, usage: UsageOut
) -> dict[str, Any]:
    """构造带 usage 的收尾帧：`choices` 为空数组，只有 `usage`。

    这是 OpenAI 流式协议里表示"这一轮用量"的既定写法。放在 `[DONE]` 之前发，
    客户端既可以把它当普通帧忽略，也可以拿它填 token 与成本 —— 两种都合法。
    """
    chunk = ChatCompletionChunk(
        id=request_id,
        created=created,
        model=model,
        choices=[],
        usage=usage,
    )
    return chunk.model_dump()


def display_model(requested_model: str) -> str:
    """把 `deepseek/deepseek-flash` 变成 OpenAI 风格的 `deepseek-flash`。

    对外展示与账本都用裸名：前端拿 `provider/name` 去查价目表查不到，
    `usage.by_model` 里混两种写法也会把同一个模型的统计拆成两行。
    """
    return requested_model.split("/", 1)[1] if "/" in requested_model else requested_model


__all__ = [
    "KEEPALIVE_INTERVAL_S",
    "PING_FRAME",
    "chunk_payload",
    "display_model",
    "sse_data",
    "usage_chunk_payload",
]
