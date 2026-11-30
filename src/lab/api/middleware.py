"""W2-D4：请求 ID 与访问日志中间件。

为什么用纯 ASGI 中间件，而不是 `@app.middleware("http")` / `BaseHTTPMiddleware`：
- `BaseHTTPMiddleware` 会额外包一层内存流，在 SSE 这种长连接上可能影响逐块发送
  和客户端断开检测；
- 纯 ASGI 中间件只包装 `send`，不改 `receive`，对流式响应最安全。

请求 ID 的来源：
1. 客户端通过 `X-Request-ID` 传进来（便于跨服务串联链路）；
2. 没有传或格式不合法时，服务端生成 `req-xxxxxxxxxxxx`。
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lab.core import request_scope
from lab.core.logging import get_logger
from lab.core.metrics import MetricsRegistry

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_MAX_LENGTH = 128
METRICS_PATH = "/metrics"
access_logger = get_logger("lab.api.access")
# 访问日志必须主动开到 INFO：父 logger 可能是 WARNING，Record 连创建都不会发生。
access_logger.setLevel("INFO")


def new_request_id() -> str:
    """生成一个短请求 ID，足够日志/排查使用，不会泄露内部信息。"""
    return f"req-{uuid.uuid4().hex[:12]}"


def resolve_request_id(headers: Headers) -> str:
    """优先复用客户端传来的请求 ID；空值、超长值一律重新生成，避免日志污染。"""
    incoming = headers.get(REQUEST_ID_HEADER)
    if incoming:
        incoming = incoming.strip()
        if 0 < len(incoming) <= REQUEST_ID_MAX_LENGTH:
            return incoming
    return new_request_id()


class RequestIdMiddleware:
    """把 request_id 放进 `request.state`，并在响应头回传。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # WebSocket / lifespan 不处理，原样放行。
            await self.app(scope, receive, send)
            return

        request_id = resolve_request_id(Headers(scope=scope))

        # Starlette 的 Request.state 底层就是 scope["state"]，在中间件里写好，
        # 后面的异常处理器和路由都能直接读取，不需要再生成一次。
        state: dict[str, Any] = scope.setdefault("state", {})
        state["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers.append(REQUEST_ID_HEADER, request_id)
            await send(message)

        # 同时绑到 ContextVar：路由之外（例如 `to_thread` 里跑的模型调用）
        # 读不到 `request.state`，但读得到这个 —— 余额快照靠它把
        # before/after 配对成「同一请求花了多少」。
        with request_scope.bound(request_id):
            await self.app(scope, receive, send_with_request_id)


class AccessLogMiddleware:
    """记录每个 HTTP 请求的 method/path/status/latency/request_id。

    纯 ASGI 实现同样是为了不碰 `receive`，不会破坏 SSE 的逐块发送。
    日志只记录元数据，不记录请求体/响应体，避免把用户文本或密钥写进日志。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "-"))
        path = str(scope.get("path", "-"))
        start = time.perf_counter()
        status_code = 500  # 如果连 response.start 都没发出去，按 500 记录

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            latency_ms = (time.perf_counter() - start) * 1000
            state = scope.get("state") or {}
            request_id = state.get("request_id", "-")
            access_logger.info(
                "%s %s -> %s %.2fms request_id=%s",
                method,
                path,
                status_code,
                latency_ms,
                request_id,
                extra={
                    "event": "http_access",
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status": status_code,
                    "latency_ms": round(latency_ms, 3),
                },
            )


class MetricsMiddleware:
    """记录 Prometheus 指标：请求计数、延迟直方图、当前并发。

    放在中间件栈最外层，统计到的延迟包含访问日志、请求 ID 等全部处理开销。
    跳过 `/metrics` 自身：抓取请求不该被算进业务 QPS，否则每 15 秒一次的
    Prometheus scrape 会污染错误率和延迟分位。
    """

    def __init__(self, app: ASGIApp, *, registry: MetricsRegistry) -> None:
        self.app = app
        self.registry = registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == METRICS_PATH:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "-"))
        path = str(scope.get("path", "-"))
        start = time.perf_counter()
        status_code = 500  # 连 response.start 都没发出去时按 500 记录

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        self.registry.request_started()
        try:
            await self.app(scope, receive, send_with_status)
        finally:
            # 无论正常返回、客户端断开还是抛异常，都要归还并发名额并记录指标。
            self.registry.finish_request(
                method,
                path,
                status_code,
                time.perf_counter() - start,
            )
