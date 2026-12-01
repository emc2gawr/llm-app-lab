"""W2-D1/D2/D3/D4/D5 + W3-D2：FastAPI 应用骨架、聊天、SSE、结构化抽取、演示页、用量账本。

为什么用 `create_app()` 工厂函数，而不是在模块顶层直接 `app = FastAPI()`？
1. 测试可以创建多个互不影响的 app 实例（配合 `dependency_overrides` 换假客户端）；
2. 以后要按环境注入不同配置（dev/prod）时，只改工厂的参数；
3. uvicorn 仍可用 `lab.api.main:app` 启动（模块末尾保留一个默认实例）。

本模块路由：
- `GET /`：浏览器打字机演示页（D5）
- `GET /healthz`：存活探针
- `POST /v1/chat/completions`：OpenAI 兼容对话；`stream=false` 返回 JSON，
  `stream=true` 返回 `text/event-stream`（SSE）
- `POST /v1/extract`：按 JSON Schema 从自然语言中抽取结构化对象
- `GET /admin/usage`：查看进程内累计 token / 成本（W3-D2）
- `GET /admin/resilience`：熔断器 / 并发闸门 / 超时配置的只读快照（W3-D6）
- `GET /metrics`：Prometheus 文本格式的 QPS / 延迟直方图 / 并发指标（W3-D2）

W2-D2 模块 3 的加固点（参考 LiteLLM Proxy 的实现）：
- `ClosingStreamingResponse`：客户端断开 / 响应结束时关闭上游生成器，
  对应 LiteLLM 的 `_UpstreamClosingStreamingResponse`；
- `_sse_stream(..., keepalive_interval=...)`：等待下一块超过阈值时发
  `: ping\n\n` 心跳，对应 LiteLLM 的 `wrap_sse_stream_with_keepalive_pings`。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from json_repair import loads as repair_json_loads
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from lab import usage_store
from lab.agent import compaction
from lab.agent.compaction import (
    DEFAULT_CHAT_CONTEXT_TOKENS,
    DEFAULT_CHAT_KEEP_RECENT_MESSAGES,
)
from lab.api.agent_routes import register_agent_routes
from lab.api.ask_routes import register_ask_routes
from lab.api.audit_routes import register_audit_routes
from lab.api.auth import require_token
from lab.api.chat_routes import register_chat_routes
from lab.api.deps import ClientDep, UsageLedgerDep
from lab.api.errors import ExtractionError, error_body, register_exception_handlers
from lab.api.mcp_routes import register_mcp_routes
from lab.api.middleware import AccessLogMiddleware, MetricsMiddleware, RequestIdMiddleware
from lab.api.provider_routes import register_provider_routes
from lab.api.rag_routes import register_rag_routes
from lab.api.rag_settings_routes import register_rag_settings_routes
from lab.api.schemas import (
    AssistantMessage,
    ChatCompactionOut,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ExtractRequest,
    ExtractResponse,
    UsageOut,
)
from lab.api.settings_routes import register_settings_routes
from lab.api.sse import (
    KEEPALIVE_INTERVAL_S,
    chunk_payload,
    display_model,
    sse_data,
    usage_chunk_payload,
)
from lab.core.client import LLMClient
from lab.core.config import get_settings
from lab.core.errors import AppError, ContextWindowExceeded
from lab.core.logging import setup_logging
from lab.core.metrics import MetricsRegistry
from lab.core.usage import UsageLedger, UsageRecord
from lab.paths import console_assets_dir, web_assets_dir
from lab.providers.base import LLMResponse, StreamUsage

logger = logging.getLogger(__name__)

APP_NAME = "llm-app-lab"
APP_VERSION = "0.4.0"

# 抽取任务的系统提示词：明确“只输出 JSON”，配合 response_format 双重约束。
EXTRACT_SYSTEM_PROMPT = (
    "你是一个严格的数据抽取引擎。只输出一个 JSON 对象，不要输出 Markdown 代码块、"
    "解释文字或任何额外内容。输出必须符合用户提供的 JSON Schema。"
)

# 解析失败时最多调用模型几次：第一次 + 最多两次纠错重试。
# 为什么限制 3 次：每次重试都是真实 token 成本；3 次还失败说明任务本身不适合当前模型，
# 继续重试只会烧钱并拖长响应时间。
EXTRACT_MAX_ATTEMPTS = 3


class _DisconnectCheck(Protocol):
    """`_sse_stream` 只需要判断客户端是否断开，单元测试可传假对象。"""

    async def is_disconnected(self) -> bool: ...


def _new_request_id() -> str:
    """兜底生成请求 ID；正常请求由 `RequestIdMiddleware` 提前写入 state。"""
    return f"req-{uuid.uuid4().hex[:12]}"


def _current_request_id(request: Request) -> str:
    """取中间件生成的 request_id，并保证响应体 id 与响应头 X-Request-ID 一致。"""
    return getattr(request.state, "request_id", None) or _new_request_id()


def _record_usage(
    ledger: UsageLedger,
    request_id: str | None,
    route: str,
    response: LLMResponse,
) -> None:
    """把一次成功调用的 usage 记进账本；成本由 provider 已经算好。"""
    ledger.record(
        UsageRecord(
            request_id=request_id,
            route=route,
            model=response.model,
            provider=response.provider,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            cached_tokens=response.usage.cached_tokens,
            cost_usd=response.cost_usd,
            latency_ms=response.latency_ms,
        )
    )


def _record_compaction_usage(
    ledger: UsageLedger,
    request_id: str,
    route: str,
    compacted: compaction.Compacted,
    latency_ms: int,
) -> None:
    """把「摘要那一次模型调用」也记进账本。

    不记的话 token 与成本都是假账：一次压缩要把几万 token 的历史重读一遍，
    常常比一次普通生成还贵。用户看用量时不会知道有一部分花在「让对话能继续
    下去」上 —— 而那恰恰是最该被看见的成本。
    """
    if compacted.usage is None:  # pragma: no cover - compact_history 成功时必有
        return
    ledger.record(
        UsageRecord(
            request_id=request_id,
            route=route,
            model=compacted.model or "unknown",
            provider=compacted.provider or "unknown",
            prompt_tokens=compacted.usage.prompt_tokens,
            completion_tokens=compacted.usage.completion_tokens,
            cached_tokens=compacted.usage.cached_tokens,
            cost_usd=compacted.cost_usd,
            latency_ms=latency_ms,
        )
    )


def _chat_compacted_frame(
    *,
    request_id: str,
    created: int,
    model: str,
    compacted: ChatCompactionOut,
    reason: str,
) -> dict[str, Any]:
    """流式里「历史被压过一段」的提示帧。

    和 Agent 那条 `context_compacted` 帧形状一致（前端可以共用一套解析），
    但多带 `summary`：对话模式没有服务端历史，摘要只能靠这条帧送到前端，
    再由前端下一次请求带回来。少这个字段，压缩就等于数据丢失。

    时间上的位置是**正文第一帧之前** —— 必须在模型开口之前说清「你看到的历史
    是被压过的」，否则客户端会以为是「答到一半追加了一条提示」。
    """
    return {
        "type": "context_compacted",
        "id": request_id,
        "created": created,
        "model": model,
        "dropped": compacted.dropped,
        "kept": compacted.kept,
        "summary_chars": len(compacted.summary),
        "summary": compacted.summary,
        "reason": reason,
    }


def _compact_for_chat(
    messages: list[dict[str, Any]],
    *,
    client: LLMClient,
    model: str | None,
    ledger: UsageLedger,
    request_id: str,
    route: str,
) -> tuple[list[dict[str, Any]], ChatCompactionOut] | None:
    """撞到超窗时压一次早期历史。同步函数，必须在 `run_in_threadpool` 里调。

    返回 `None` 表示**压不动**（历史太短、全是最近的消息，或者压缩本身失败）——
    调用方应当把原始的超窗错误抛出去。压不动还硬发一次空历史只会再撞一次，
    白花一次上游调用，而且用户看到的错误会从「输入太长」变成更难懂的东西。

    为什么压缩失败也返回 None 而不是抛：压不动的原因（摘要调用自己超窗、
    上游 5xx、模型返回空摘要）和用户真正需要知道的「你这次输入太长了」
    是两件事。把后者的错误盖掉，只会让人去查错方向。
    """
    started = time.perf_counter()
    try:
        compacted = compaction.compact_history(
            messages,
            client=client,
            model=model,
            keep_recent=DEFAULT_CHAT_KEEP_RECENT_MESSAGES,
        )
    except Exception:
        logger.warning("对话模式上下文压缩失败，按原始错误返回", exc_info=True)
        return None
    if compacted is None:
        return None
    _record_compaction_usage(
        ledger,
        request_id,
        route,
        compacted,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return compacted.messages, ChatCompactionOut(
        summary=compacted.summary,
        dropped=compacted.dropped,
        kept=compacted.kept,
    )


# JSON Schema 的 type -> Python 类型。支持标量、数组和嵌套 object；
# `$ref` / `anyOf` 等高级特性暂不支持，未识别的类型退化为 Any（不阻断抽取）。
_JSON_TYPE_MAP: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


def _json_type_to_python(prop: dict[str, Any], *, model_name: str) -> Any:
    """把单个字段的 JSON Schema 定义映射成 Python 类型。"""
    type_name = prop.get("type")
    if type_name == "object":
        properties = prop.get("properties")
        if isinstance(properties, dict) and properties:
            return _schema_to_pydantic(prop, model_name=model_name)
        return dict[str, Any]
    if type_name == "array":
        items = prop.get("items")
        if isinstance(items, dict):
            item_type = _json_type_to_python(items, model_name=f"{model_name}Item")
            # item_type 是运行时动态生成的类型，mypy 无法把它当类型变量处理。
            return list[item_type]  # type: ignore[valid-type]
        return list[Any]
    if not isinstance(type_name, str):
        return Any
    return _JSON_TYPE_MAP.get(type_name, Any)


def _schema_to_pydantic(
    schema: dict[str, Any], *, model_name: str = "ExtractResult"
) -> type[BaseModel]:
    """把 object schema 递归转成 Pydantic 模型。

    为什么不用 `json.loads` 后手工判断类型：
    - Pydantic 会统一处理必填字段、类型转换和错误信息；
    - 同一个 schema 既能给模型看，也能在本地做最终裁判，避免“模型说它是 JSON”就信。

    嵌套 object 会递归生成一个子模型；数组的 `items` 也会递归解析，
    因此 `[{...}, {...}]` 这种常见结构也能逐项校验，而不是只当 `list[Any]` 放过。
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        raise ExtractionError("JSON Schema 必须包含非空 properties", detail=model_name)

    required = set(schema.get("required") or [])
    fields: dict[str, Any] = {}
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            raise ExtractionError("JSON Schema 字段定义不合法", detail=f"字段 {name} 必须是对象")
        field_type = _json_type_to_python(prop, model_name=f"{model_name}_{name}")
        description = prop.get("description")
        if name in required:
            fields[name] = (field_type, Field(..., description=description))
        else:
            # 非必填字段允许缺失；`field_type | None` 同时接受 null。
            fields[name] = (field_type | None, Field(default=None, description=description))
    return create_model(model_name, __config__=ConfigDict(extra="forbid"), **fields)


def _load_json_with_repair(content: str) -> dict[str, Any]:
    """先严格解析；失败后用 json_repair 修复，但最终必须是一个 JSON 对象。

    典型可修复场景：模型输出尾逗号、单引号、少右括号、Markdown 代码块包裹等。
    """
    try:
        parsed: Any = json.loads(content)
    except json.JSONDecodeError:
        try:
            parsed = repair_json_loads(content)
        except Exception as exc:  # json_repair 可能抛 ValueError/TypeError
            raise ExtractionError("模型返回的内容不是合法 JSON", detail=content[:300]) from exc
        if not isinstance(parsed, dict):
            raise ExtractionError("模型返回的内容不是合法 JSON", detail=content[:300]) from None

    if not isinstance(parsed, dict):
        raise ExtractionError("模型返回的 JSON 不是对象", detail=type(parsed).__name__)
    return parsed


def _parse_extraction(content: str, schema: dict[str, Any]) -> dict[str, Any]:
    """解析模型输出（允许 json_repair 修复），再用动态 Pydantic 模型做最终校验。"""
    parsed = _load_json_with_repair(content)
    try:
        result_model = _schema_to_pydantic(schema)
        validated = result_model.model_validate(parsed)
    except ValidationError as exc:
        raise ExtractionError("模型返回的 JSON 不符合 schema", detail=str(exc)[:500]) from exc

    return validated.model_dump()


def _extract_with_retry(
    client: Any,
    messages: list[dict[str, str]],
    schema: dict[str, Any],
    *,
    temperature: float,
    max_tokens: int | None,
    ledger: UsageLedger | None = None,
    request_id: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    """抽取失败时把错误反馈给模型，让它按 schema 重新输出。

    只在“解析失败 / 不符合 schema”时重试；如果是 provider 超时、限流或网络错误，
    直接向上抛，交给 core 层的 RetryPolicy / FallbackChain 处理，避免两层各重试一遍。
    """
    conversation = list(messages)
    last_error: ExtractionError | None = None

    for attempt in range(1, EXTRACT_MAX_ATTEMPTS + 1):
        result = client.complete(
            conversation,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        if ledger is not None:
            _record_usage(ledger, request_id, "/v1/extract", result)
        try:
            data = _parse_extraction(result.content, schema)
        except ExtractionError as exc:
            last_error = exc
            if attempt >= EXTRACT_MAX_ATTEMPTS:
                break
            # 把模型上一次的错误输出和“哪里错了”一起喂回去，给它一次纠正机会。
            conversation = [
                *conversation,
                {"role": "assistant", "content": result.content},
                {
                    "role": "user",
                    "content": (
                        f"你上一次的输出不符合要求：{exc.message}。"
                        "请只重新输出一个符合下面 JSON Schema 的 JSON 对象，不要解释：\n"
                        f"{json.dumps(schema, ensure_ascii=False)}"
                    ),
                },
            ]
            continue
        return result, data

    if last_error is None:  # pragma: no cover - 循环至少执行一次
        raise ExtractionError("结构化抽取失败")
    raise last_error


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


class ClosingStreamingResponse(StreamingResponse):
    """SSE 响应：无论正常结束还是客户端断开，都关闭上游同步生成器。

    这是 LiteLLM `_UpstreamClosingStreamingResponse` 的简化版：
    `StreamingResponse` 负责把异步生成器写给客户端；本类在 `finally` 里
    额外关闭同步的 `LLMClient.stream()` 生成器，避免客户端断开后 httpx
    连接和上游模型调用继续挂着（白烧 token）。
    """

    def __init__(
        self,
        content: AsyncIterator[str],
        upstream: Iterator[str],
        **kwargs: Any,
    ) -> None:
        super().__init__(content, **kwargs)
        self._upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            _close_iterator(self._upstream)


async def _sse_stream(
    request: _DisconnectCheck,
    iterator: Iterator[str],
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
) -> AsyncIterator[str]:
    """把同步的 `LLMClient.stream()` 适配成 SSE 异步生成器。

    三个关键点：
    1. 同步迭代器在线程池里 `next()`，不能阻塞事件循环；
    2. `request.is_disconnected()` 每块检查一次，客户端走了就停止拉上游，避免白花钱；
    3. 等待下一块时用 `asyncio.wait_for` 加超时，超时就发 `: ping\n\n` 心跳；
       这里用 `asyncio.shield` 保护正在等待的 task，超时只发心跳、不取消上游读取。

    `leading` 是正文之前要先发的帧（目前只有对话模式压缩后的 `context_compacted`）。
    由调用方在预取首块时算好传进来：那时还没开始发响应体，是唯一能改状态码的时机。

    `usage_sink` 是上游流式收尾时写入用量的列表（由 `client.stream(on_usage=...)` 填）。
    流正常走完时，本函数把用量拼成最后一帧发出去并记账；客户端中途断开、
    或上游根本没给 usage 时，这一帧就不发 —— 宁可不报，也不估算。

    `route` 是记账时用的路由名。W7 之前这里硬编码 `/v1/chat/completions`；
    加了 `/v1/agent/chat` 之后必须由调用方给，否则 Agent 的流式用量会全记到
    聊天路由名下 —— 按路由看成本时两个功能的账混在一起，**而且不会报错**。
    """
    next_task: asyncio.Task[str | None] | None = None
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
            next_task = asyncio.ensure_future(run_in_threadpool(_next_or_none, iterator))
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
        # 响应头已经发出，改不了 HTTP 状态码了；只能发一个 SSE error 事件。
        # 这是和普通接口最大的区别：流式错误必须用“流内协议”告诉客户端。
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
        # 客户端断开时 next_task 可能还在线程池里跑，先取消它再关闭生成器。
        if next_task is not None and not next_task.done():
            next_task.cancel()
        _close_iterator(iterator)


@asynccontextmanager
async def _mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期里管两件进程级的东西：MCP 连接、审批登记处。

    ## 为什么审批登记处也在这里

    `request_id -> asyncio.Future` 这张表必须被**所有请求**看到：SSE 那条
    协程在 `await` 答复，答复从另一条 HTTP 连接进来。所以它不能是「每请求
    一份」，只能是进程级一份。

    放 `app.state` 而不是模块级单例：测试可以造两个互不干扰的 app，
    也让"谁拥有它"在代码里有个明确的答案（lifespan 拥有、路由借用）。

    关停时 `cancel_all()`：否则正在 `await` 的协程在进程退出前拿不到结局，
    uvicorn 会等到超时再硬杀，日志里出现一堆"task was destroyed but it is
    pending"——这种噪声会让人以为关停逻辑坏了。

    ## 为什么管 MCP 连接

    为什么必须放在 lifespan 而不是"第一次用到时懒加载"：

    * MCP 服务器大多是 `npx` 起的子进程，冷启动 2～30 秒。放在请求路径里就是
      "用户问第一句话，先卡十秒"；放在 lifespan 里，这段时间和 uvicorn 启动
      重叠，用户看到的是"启动慢一点"而不是"提问没反应"。
    * **子进程要有人收尸**。懒加载方案下没人知道该在什么时候 `close()`，
      进程退出时留下一堆孤儿 node 进程 —— 这是本地应用最招骂的一类 bug。

    连不上任何服务器都不该让应用起不来：`start()` 内部逐台隔离，失败只记
    诊断（`lab doctor` 会把它们打出来）。没有配置文件时管理器是空的，
    `start()` 立刻返回，等于这条路不存在 —— 没配 MCP 的用户行为完全不变。

    `lab.mcp.manager` 在函数里 import：它会把 `mcp` SDK（连带 anyio /
    jsonschema / httpx-sse）拉进来，而 `lab.api.main` 是 `lab doctor`、
    `lab init` 都会 import 的模块。A3 实测过"重依赖只在用时 import"能把
    `import lab.paths` 从 1.4 秒降到 0.1 秒，这里沿用同一取向。
    """
    from lab.agent.approval import ApprovalBroker
    from lab.mcp.manager import build_manager

    #: 审批登记处（W8-B3）。must be process-wide：答复走另一条 HTTP 连接。
    #: 这也决定了 uvicorn 必须单 worker —— 多 worker 时两条连接可能落在不同
    #: 进程，`Future` 不在一个地址空间。`lab serve` 本来就用单 worker。
    approvals = ApprovalBroker()
    app.state.approval_broker = approvals

    manager = build_manager()
    app.state.mcp_manager = manager
    try:
        await manager.start()
    except Exception:  # noqa: BLE001 —— MCP 是增强功能，坏了也不能让服务起不来
        logger.exception("MCP 服务器初始化失败，本次不带 MCP 工具运行")
    try:
        yield
    finally:
        # 先撤回待审请求再关 MCP：正在等审批的协程要拿到 `cancelled`
        # 才能干净收尾，否则它们挂到 uvicorn 超时被硬杀。
        cancelled = approvals.cancel_all()
        if cancelled:
            logger.info("关停时撤回了 %d 个待审批请求", cancelled)
        try:
            await manager.stop()
        except Exception:  # noqa: BLE001 —— 关闭阶段的异常不该覆盖真正的退出原因
            logger.exception("关闭 MCP 服务器时出错")


def create_app(
    *,
    cors_origins: list[str] | None = None,
    log_level: str = "INFO",
    log_json: bool = True,
    metrics: MetricsRegistry | None = None,
    web_dist: Path | None = None,
    console_dist: Path | None = None,
) -> FastAPI:
    """创建 FastAPI 应用：W2 的路由会逐步注册到这个工厂里。

    `cors_origins` 默认 `["*"]` 只适合本地开发；生产必须传具体域名，
    并且不要和 `allow_credentials=True` 搭配通配符。

    `log_json=True`：API 日志默认一行一个 JSON，便于日志平台检索；
    本地调试想看图省眼的格式时传 `log_json=False`。

    `metrics` 允许测试注入独立注册表，避免多个 app 实例共用全局计数。

    `web_dist` 是前端构建产物目录（W6.5）。传 None 时按 `WEB_DIST` 环境变量 →
    `lab.paths.web_assets_dir()`（检出用仓库 `web/dist`，安装版用包内的 `web_dist`）
    的顺序回退；目录不存在就静默跳过挂载，这样 CI（没有前端产物）和
    `pytest` 都不需要为先建 `dist` 而多一步。做成参数而不是在工厂里直接
    `get_settings()`，是为了测试能用 `tmp_path` 造一个假 dist，不必去改环境变量。

    `console_dist` 是控制台（网关管理台，`web/console.html`）的构建产物目录，
    回退顺序同 `web_dist`：参数 → `CONSOLE_DIST` → `lab.paths.console_assets_dir()`。
    目录不存在或没有 `index.html` 就静默不挂，`/console/` 退化成普通 404；
    控制台是 hash 路由，所以只需要这一个入口，没有 SPA fallback 路由。
    """
    if not logging.getLogger().handlers:
        # 本地直接跑 / uvicorn 启动时配置统一日志；pytest 已装 handler 时不要重置。
        setup_logging(log_level, json_format=log_json)
    metrics_registry = metrics or MetricsRegistry()
    app = FastAPI(
        title="llm-app-lab API",
        version=APP_VERSION,
        description="把 W1 的 LLMClient 包成 HTTP 服务：非流式 / SSE 流式 / 结构化输出。",
        lifespan=_mcp_lifespan,
    )
    # 中间件注册顺序（后注册的越靠外层）：Metrics → AccessLog → RequestId → CORS。
    # Metrics 放最外层，才能统计到包含访问日志、请求 ID、CORS 在内的完整请求耗时。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins if cors_origins is not None else ["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(MetricsMiddleware, registry=metrics_registry)
    register_exception_handlers(app)
    # W4-D6：上传 / 检索两个端点单独一个模块，避免这个工厂继续膨胀。
    register_ask_routes(app)
    register_rag_routes(app)
    # W6.5 二期：自定义 provider 的 CRUD + `/v1/models`。
    register_provider_routes(app)
    register_settings_routes(app)
    # W8-B3：「向量与精排」的运行期覆盖（data/rag.json），设置页的四个端点。
    register_rag_settings_routes(app)
    # W8-F2：MCP 服务器的 CRUD + 连通性探测。
    register_mcp_routes(app)
    # W6.5 补 3：对话页的多会话读写。
    register_chat_routes(app)
    # W7-D4：带工具调用的 Agent 端点（SSE，多下发工具轨迹帧）。
    register_agent_routes(app)
    # D：审计日志的只读查询（数据由各业务端点写入，这里不给写接口）。
    register_audit_routes(app)

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        """根路径直接进对话界面。

        W2/W3 时期这里是 `page.py` 里的单页调试台（一个 1024 行的 HTML 字符串，
        自带五个 tab）。前端、控制台都由 `/app/`、`/console/` 提供之后它就没有
        存在理由了，于是整页删掉，根路径只做一次跳转。

        用 302 而不是 301：装在前面的反代会改 host，永久跳转会被浏览器缓存住，
        将来想换个落点就得让用户清缓存。
        """
        return RedirectResponse(url="/app/", status_code=302)

    # ---------------------------------------------------------------- W6.5: Web UI
    # 挂在 `/app`；根路径只做 302 跳转（老的打字机页面已随 `page.py` 一起删掉）。
    #
    # 用 `StaticFiles` 而不是手写 `@app.get("/app/{path:path}")`：后者要自己做
    # 路径穿越防护（`../../.env`），`StaticFiles` 已经处理完了。
    # `html=True` 让 `GET /app/` 直接吐 index.html；`GET /app` 会被 307 到 `/app/`，
    # 这是 Starlette 的既有行为，前端不需要感知。
    # 不存在 SPA fallback 路由：这个前端没有 react-router，刷新子路径的唯一入口就是 `/app/`。
    # 三级回退：显式参数（测试注入）-> WEB_DIST 环境变量 -> lab.paths（检出用
    # `web/dist`，安装版用打进 wheel 的 `lab/web_dist`）。旧写法自己拼
    # `parents[3]`，装成 wheel 后指向 venv，前端就"消失"了。
    dist = web_dist or get_settings().web_dist or web_assets_dir()
    if dist.is_dir() and (dist / "index.html").is_file():
        # 两个条件都要：`StaticFiles` 在目录不存在时构造即抛 RuntimeError；
        # 而目录存在但没有 index.html 说明构建中断，挂上去只会 404，不如当它没构建。
        app.mount("/app", StaticFiles(directory=dist, html=True), name="web")

    console = console_dist or get_settings().console_dist or console_assets_dir()
    if console.is_dir() and (console / "index.html").is_file():
        # 两个条件的原因同上面 `/app`：`StaticFiles` 在目录不存在时构造即抛
        # RuntimeError；目录在但没有 index.html 说明构建中断，挂上去只会 404。
        app.mount("/console", StaticFiles(directory=console, html=True), name="console")

    @app.get("/healthz", tags=["ops"], summary="健康检查")
    def healthz() -> dict[str, Any]:
        """给负载均衡 / 容器探针用：只证明进程活着，不检查上游模型。

        注意：健康检查故意不调用 LLM——否则上游一抖动，K8s 会把整个 Pod 重启。

        `auth_required` 不是探针要的字段，是前端要的：`API_TOKEN` 留空时
        `require_token` 直接放行，那前端就不该显示「访问令牌」那一栏（填了也没用）；
        配了才显示（否则用户 401 之后在界面上找不到地方填，只能开 devtools）。
        这个判断只有后端能做，而 `/healthz` 是前端启动就会调的端点，顺路带上。
        """
        return {
            "status": "ok",
            "service": APP_NAME,
            "version": APP_VERSION,
            "auth_required": get_settings().api_token is not None,
        }

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics() -> Response:
        """Prometheus 抓取入口：返回 text exposition format。

        这里不返回 JSON：Prometheus 只认纯文本指标。QPS、P95、错误率都由
        PromQL 在查询时计算，避免服务端为每个查询做聚合。
        """
        return Response(
            content=metrics_registry.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get(
        "/admin/usage",
        tags=["admin"],
        summary="查看用量：进程内累计 + 落盘的历史明细",
        dependencies=[Depends(require_token)],
    )
    def admin_usage(
        ledger: UsageLedgerDep,
        recent: Annotated[int, Query(ge=0, le=1000)] = 20,
        limit: Annotated[int, Query(ge=1, le=usage_store.MAX_LIMIT)] = (usage_store.DEFAULT_LIMIT),
        before_id: Annotated[int | None, Query(ge=1)] = None,
        route: Annotated[str | None, Query(max_length=80)] = None,
        model: Annotated[str | None, Query(max_length=200)] = None,
        provider: Annotated[str | None, Query(max_length=80)] = None,
        since: Annotated[float | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        """返回两组数字：进程内累计 + 落盘的历史明细（可分页、可筛选）。

        `recent` 是**进程内**账本的最近 N 条（默认 20，上限 1000 = 环形缓冲容量），
        给仪表盘/账单那些「这一段时间在干什么」的视角用；
        `events` 是**落盘历史**（D1），给日志页用：游标分页（`before_id`）、
        可按 route / model / provider / since 过滤，`history_total` 是满足筛选的
        总条数，用来显示「总计」和判断有没有下一页。

        为什么要两套：进程内账本重启归零、只存 1000 条，答不了「上周三那次
        超时是哪家渠道」；而历史表每次查询都要过磁盘，不适合仪表盘每 5 秒轮询。
        """
        snapshot = ledger.snapshot(recent=recent)
        events = usage_store.query(
            route=route,
            model=model,
            provider=provider,
            since=since,
            limit=limit,
            before_id=before_id,
        )
        last_id = events[-1].id if events else None
        snapshot["events"] = [event.to_public() for event in events]
        snapshot["history_total"] = usage_store.total(
            route=route, model=model, provider=provider, since=since
        )
        snapshot["has_more"] = (
            last_id is not None
            and len(events) == limit
            and bool(
                usage_store.query(
                    route=route,
                    model=model,
                    provider=provider,
                    since=since,
                    limit=1,
                    before_id=last_id,
                )
            )
        )
        snapshot["next_before_id"] = last_id if snapshot["has_more"] else None
        return snapshot

    @app.get(
        "/admin/resilience",
        tags=["admin"],
        summary="查看熔断器、并发闸门与超时配置",
        dependencies=[Depends(require_token)],
    )
    def admin_resilience(client: ClientDep) -> dict[str, Any]:
        """暴露进程内的韧性状态：熔断器、并发占用、超时配置。

        为什么需要这个接口：`CircuitBreaker.snapshot()` 早就写好了，但 src 里一直
        没有调用方，等于熔断状态只活在内存里——`/metrics` 和 `/admin/usage` 都看不见它。
        排查「为什么开始 503」时，第一步就是确认某个 deployment 是不是已经 open。

        注意：和 `/admin/usage` 一样没有鉴权，只能在内网或本地开发暴露。
        """
        settings = client.settings
        return {
            "circuit_breakers": client.cooldown.snapshot(),
            "concurrency": {
                "max_concurrency": client.limiter.max_concurrency,
                "in_flight": client.limiter.in_flight,
                "queue_timeout_s": client.limiter.acquire_timeout,
            },
            "timeouts": {
                "connect_s": settings.connect_timeout_s,
                "read_s": settings.effective_read_timeout_s,
            },
        }

    @app.post(
        "/v1/chat/completions",
        response_model=None,
        tags=["chat"],
        summary="对话（非流式 / SSE 流式）",
        dependencies=[Depends(require_token)],
        responses={
            200: {"description": "非流式返回 JSON；stream=true 时返回 text/event-stream 分块"}
        },
    )
    async def chat_completions(
        payload: ChatCompletionRequest,
        request: Request,
        client: ClientDep,
        ledger: UsageLedgerDep,
    ) -> ChatCompletionResponse | StreamingResponse:
        """OpenAI 兼容入口：Pydantic 校验 → LLMClient → 统一响应。

        `stream=false` 走 `client.complete()`；
        `stream=true` 走 `client.stream()`，再包装成 SSE。
        """
        # Pydantic 模型 -> 核心层需要的 list[dict[str, str]]
        #
        # `inject_context_summary` 把客户端带回来的摘要插在 system 之后：对话模式
        # 没有服务端历史，被压缩掉的早期轮次只能靠这条摘要续上。
        messages = compaction.inject_context_summary(
            [m.model_dump() for m in payload.messages], payload.context_summary
        )
        request_id = _current_request_id(request)

        # ---- 主动压缩（对话档 256k）----
        # 任务模式能在「上一步实测 prompt_tokens 超 48k」时提前压缩，是因为它有
        # 服务端历史、拿得到上游亲口报的实测值。对话档不一样：服务端不留状态，
        # 手里只有这一串消息，没有任何实测值可参考 —— 所以这里按**估算值**判断，
        # 估算器与切片共用同一份口径（`lab.core.tokens`，误差约 ±15%）。
        #
        # 估低了会怎样：估低了就不会提前压，请求照发，上游报超窗，走下面那条
        # `ContextWindowExceeded` 的兜底路 —— 所以这里不需要估得很准。
        #
        # 为什么压完还要留着兜底：一次压缩最多减到「保留最近 8 条」，如果那 8 条
        # 本身就装不下（一条二十万字的粘贴），主动压缩压不动，还是得靠兜底那条路
        # 把原始错误抛给用户。
        proactive_out: ChatCompactionOut | None = None
        if compaction.estimate_messages_tokens(messages) >= DEFAULT_CHAT_CONTEXT_TOKENS:
            proactive_pair = await run_in_threadpool(
                _compact_for_chat,
                messages,
                client=client,
                model=payload.model,
                ledger=ledger,
                request_id=request_id,
                route="/v1/chat/completions",
            )
            if proactive_pair is not None:
                messages, proactive_out = proactive_pair

        if not payload.stream:
            # 沿用主动压缩的结果（压过就报给客户端，没压过就是 None）
            compaction_out: ChatCompactionOut | None = proactive_out
            try:
                result = client.complete(
                    messages,
                    temperature=payload.temperature,
                    max_tokens=payload.max_tokens,
                    # 显式模型优先（不传 = 默认部署，与之前完全一致）；
                    # 未知模型不报错，靠 FallbackChain 退回默认部署。
                    model=payload.model,
                    # None = 不表态（与之前完全一致）；False = 请上游关思考。
                    thinking=payload.thinking,
                )
            except ContextWindowExceeded:
                # 输入超过窗口：压短历史再发一次。只重试一次 —— 压完还超通常是
                # 单条消息本身就装不下（一条二十万字的粘贴），再压也没用。
                compacted_pair = await run_in_threadpool(
                    _compact_for_chat,
                    messages,
                    client=client,
                    model=payload.model,
                    ledger=ledger,
                    request_id=request_id,
                    route="/v1/chat/completions",
                )
                if compacted_pair is None:
                    raise
                messages, compaction_out = compacted_pair
                result = client.complete(
                    messages,
                    temperature=payload.temperature,
                    max_tokens=payload.max_tokens,
                    model=payload.model,
                    thinking=payload.thinking,
                )
            _record_usage(ledger, request_id, "/v1/chat/completions", result)
            return ChatCompletionResponse(
                id=request_id,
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
                compaction=compaction_out,
            )

        # 流式：先预取第一个 chunk，再决定 HTTP 状态码。
        # 如果上游在第一个 chunk 之前就失败，这里抛出的 AppError 还能被全局异常
        # 处理器映射成 502/504；一旦 StreamingResponse 开始发送，状态码就固定成
        # 200 了，只能发 SSE error 事件。
        #
        # 用量走 `on_usage` 回调单独回传，而不是从文本里数 token：
        # 上游最后一帧带真实 usage，`_sse_stream` 拿它同时做两件事 ——
        # 发给客户端一帧（前端能显示 token 与成本），并写进 `/admin/usage`。
        captured_usage: list[StreamUsage] = []
        started_at = time.perf_counter()
        leading: list[dict[str, Any]] = []
        if proactive_out is not None:
            # 主动压缩发生在第一个字节之前，所以这条帧一定在正文之前 ——
            # 必须在模型开口之前说清「你看到的历史是被压过的」。
            leading.append(
                _chat_compacted_frame(
                    request_id=request_id,
                    created=int(time.time()),
                    model=display_model(payload.model or client.default_model),
                    compacted=proactive_out,
                    reason="proactive",
                )
            )

        def _start_stream(messages_in: list[dict[str, Any]]) -> Iterator[str]:
            # 用参数而不是闭包捕获 `messages`：压缩之后那个变量会被重新赋值，
            # 闭包靠的是 late binding 这种说不清的东西；而这里两次调用必须分别
            # 对应「压缩前」「压缩后」两份历史，显式传参才不会读错。
            return client.stream(
                messages_in,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
                on_usage=captured_usage.append,
                model=payload.model,
                thinking=payload.thinking,
            )

        iterator = _start_stream(messages)
        try:
            try:
                first = await run_in_threadpool(_next_or_none, iterator)
            except ContextWindowExceeded:
                # 状态码还没发出去，这是唯一还来得及压缩重试的地方。
                # `_sse_stream` 内部已经是 200 之后了，只能发 SSE error 事件。
                _close_iterator(iterator)
                compacted_pair = await run_in_threadpool(
                    _compact_for_chat,
                    messages,
                    client=client,
                    model=payload.model,
                    ledger=ledger,
                    request_id=request_id,
                    route="/v1/chat/completions",
                )
                if compacted_pair is None:
                    raise
                messages, compaction_out = compacted_pair
                leading.append(
                    _chat_compacted_frame(
                        request_id=request_id,
                        created=int(time.time()),
                        model=display_model(payload.model or client.default_model),
                        compacted=compaction_out,
                        reason="overflow",
                    )
                )
                iterator = _start_stream(messages)
                first = await run_in_threadpool(_next_or_none, iterator)
        except BaseException:
            _close_iterator(iterator)
            raise

        return ClosingStreamingResponse(
            content=_sse_stream(
                request,
                iterator,
                first,
                request_id=request_id,
                created=int(time.time()),
                model=display_model(payload.model or client.default_model),
                usage_sink=captured_usage,
                ledger=ledger,
                started_at=started_at,
                leading=leading,
            ),
            upstream=iterator,
            media_type="text/event-stream",
            headers={
                # 关闭代理/浏览器缓存，避免把流式响应缓存成完整文件
                "Cache-Control": "no-cache",
                # Nginx 默认会缓冲响应；这个头让它逐块转发（生产部署时很关键）
                "X-Accel-Buffering": "no",
            },
        )

    @app.post(
        "/v1/extract",
        response_model=ExtractResponse,
        tags=["extract"],
        summary="按 JSON Schema 抽取结构化数据",
        dependencies=[Depends(require_token)],
    )
    def extract(
        payload: ExtractRequest,
        request: Request,
        client: ClientDep,
        ledger: UsageLedgerDep,
    ) -> ExtractResponse:
        """从自然语言中抽取 JSON：模型负责生成，Pydantic 负责最终裁判。

        防线的三层：
        1. 提示词明确要求“只输出 JSON 对象”；
        2. `response_format={"type": "json_object"}` 让 OpenAI 兼容服务启用 JSON mode；
        3. 本地 `json.loads` + `json_repair` 修复 + 动态 Pydantic 模型校验，模型说“这是 JSON”不算数；
        4. 解析或校验失败时，把错误反馈给模型重试，最多 `EXTRACT_MAX_ATTEMPTS` 次。
        """
        schema_text = json.dumps(payload.json_schema, ensure_ascii=False)
        messages = [
            {"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "请严格按下面的 JSON Schema 抽取字段，不要臆造原文没有的信息：\n"
                    f"{schema_text}\n\n"
                    f"原文：\n{payload.text}"
                ),
            },
        ]
        request_id = _current_request_id(request)
        result, data = _extract_with_retry(
            client,
            messages,
            payload.json_schema,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            ledger=ledger,
            request_id=request_id,
        )
        return ExtractResponse(
            id=request_id,
            created=int(time.time()),
            model=result.model,
            provider=result.provider,
            data=data,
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
