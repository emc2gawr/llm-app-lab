"""MCP 客户端：一台服务器一条连接，且这条连接可以被任意 task 复用。

## 为什么不能直接 `async with stdio_client(...)`

SDK 的两种传输内部都是 anyio 的 task group，**连接归打开它的那个 task 所有**。
在 A 任务里 `__aenter__`、在 B 任务里 `__aexit__`，anyio 会抛

    RuntimeError: Attempted to exit cancel scope in a different task
    than it was entered in

这不是 SDK 的怪癖，是结构化并发的必然结果：子进程的 stdin/stdout 由那个 task
group 守护，group 销毁时必须由创建者完成。而我们的用法是「Web 请求进来 → 连上
服务器 → 执行工具 → 关掉」，这几步由事件循环调度，**没有任何保证落在同一个
task 里**（SSE 流式响应里尤其明显）。所以这里用一个专用 task 独占连接，其他
task 通过队列提交请求：

    caller task                  owner task
    -----------                  ----------
    open() ────────────────────► 起 task → 连 → 握手 → ready
    list_tools() ──────────────► 队列 → session.list_tools() → 回填 future
    call_tool() ───────────────► 队列 → session.call_tool()  → 回填 future
    close() ───────────────────► 放哨兵 → 退出两重 async with

代价是所有调用多一次队列往返（微秒级，相对 MCP 本身几十上百毫秒可忽略），
换来的是「连接的生死只有一个 owner」，不会因为请求结束得早/晚而漏关子进程。

## 子进程的 stderr 必须接住

`stdio_client` 默认把服务器 stderr 直接透到我们自己的 stderr。服务跑在后台时
用户看不到 —— 而 `npx` 拉不起包、node 版本不对这类原因**只写在 stderr 里**，
主进程侧只剩一句 `McpError: Connection closed`。所以这里接住最后几 KB，
连不上时一并放进错误信息。

## 富内容一律显式降级

MCP 服务器可以返回图片、音频、二进制资源。我们（v1）只把文本喂给模型，但
**绝不静默丢弃**：图片变成 `[图片内容，本轮不支持] mime=image/png size=12345`。
模型看到这行会自己说「我看不到图」，而不是以为自己看到了。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, cast

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from lab.mcp.config import McpServerConfig

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注用
    from typing import TextIO

#: 建立连接（起子进程 + 协议握手）的上限。`npx -y @xxx/mcp` 首次要下载解包，
#: 30 秒经常不够，所以这里比工具调用预算宽松得多。
CONNECT_TIMEOUT_S: Final[float] = 60.0
#: 关闭时等 owner task 自己退出的时间，超时就硬 cancel。
CLOSE_TIMEOUT_S: Final[float] = 5.0
#: 接住多少字符的服务器 stderr。
STDERR_TAIL_CHARS: Final[int] = 4000
#: 请求队列上限。调用方并发再多也不该无限堆积。
QUEUE_MAXSIZE: Final[int] = 64
#: 工具列表最多翻几页（防服务器一直返回 nextCursor 把内存吃满）。
MAX_TOOL_PAGES: Final[int] = 10

_OMITTED: Final[str] = "本轮不支持，已省略内容"


class McpError(RuntimeError):
    """MCP 相关的所有失败。

    `message` 是给用户看的一句话，`detail` 是给排查用的补充（服务器 stderr、
    原始异常名）。沿用 `lab.core.errors.ConfigError` 的形状，让上层能统一处理。
    """

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message if not detail else f"{message}\n{detail}")
        self.message = message
        self.detail = detail


class McpConnectionError(McpError):
    """连不上、半路断开、或者根本没打开。"""


class McpToolError(McpError):
    """连接是好的，但这次调用失败（服务器报错、参数不被接受等）。"""


@dataclass(frozen=True)
class McpTool:
    """一个 MCP 工具，已与 SDK 的类型解耦。

    上层（`manager` / `agent`）只需要这三个字段；不让 `mcp.types.Tool` 漏进来，
    是因为那个类型的字段会随协议版本增减，而我们的工具注册表不该跟着变。
    """

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class McpCallResult:
    """一次工具调用的结果。

    `ok=False` 且带 `text` 时，`text` 仍然要给模型看 —— MCP 的错误内容也是内容
    （比如「未找到匹配的网页」），丢掉它模型就不知道该怎么改参数。
    """

    ok: bool
    text: str
    structured: dict[str, Any] | None = None


# ---------------------------------------------------------------- 内容块降级


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} 字节"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _base64_size(data: object) -> int:
    """base64 文本解码后大约多少字节（不真的解码 —— 图片可能几 MB）。"""
    if not isinstance(data, str) or not data:
        return 0
    stripped = data.strip()
    padding = len(stripped) - len(stripped.rstrip("="))
    return max(0, len(stripped) // 4 * 3 - padding)


def _mime_of(item: object) -> str:
    raw = getattr(item, "mimeType", None)
    return str(raw) if raw else "未知类型"


def _render_block(block: object) -> str:
    """把一个内容块转成文本。未知类型也必须有输出，不许返回空串。"""
    kind = getattr(block, "type", "")

    if kind == "text":
        return str(getattr(block, "text", "") or "")

    if kind == "image":
        size = _base64_size(getattr(block, "data", None))
        return f"[图片内容，{_OMITTED}] mime={_mime_of(block)} size={_format_bytes(size)}"

    if kind == "audio":
        size = _base64_size(getattr(block, "data", None))
        return f"[音频内容，{_OMITTED}] mime={_mime_of(block)} size={_format_bytes(size)}"

    if kind == "resource":
        resource = getattr(block, "resource", None)
        uri = str(getattr(resource, "uri", "") or "")
        text = getattr(resource, "text", None)
        if isinstance(text, str):
            return f"[资源 {uri}]\n{text}"
        size = _base64_size(getattr(resource, "blob", None))
        return (
            f"[二进制资源，{_OMITTED}] uri={uri} "
            f"mime={_mime_of(resource)} size={_format_bytes(size)}"
        )

    if kind == "resource_link":
        uri = str(getattr(block, "uri", "") or "")
        name = str(getattr(block, "name", "") or "")
        return f"[资源链接] name={name} uri={uri}"

    return f"[未知内容块，{_OMITTED}] type={kind or '未标注'}"


def render_content(blocks: Sequence[object]) -> str:
    """把 `CallToolResult.content` 转成给模型看的文本。

    空内容也返回一句可读的话而不是空串：空的 `role="tool"` 消息会让模型
    反复重试同一个工具（它以为调用没成功）。
    """
    if not blocks:
        return "（服务器没有返回任何内容）"
    chunks = [chunk for block in blocks if (chunk := _render_block(block).strip())]
    if not chunks:
        return "（服务器返回的内容为空）"
    return "\n".join(chunks)


# --------------------------------------------------------------- stderr 缓冲


_MAX_GROUP_DEPTH = 4
"""`ExceptionGroup` 展开的最大层数。

anyio 的 task group 会套 `ExceptionGroup(→ ExceptionGroup(→ 真异常))`，
正常两层就到头。给个上限是因为异常结构由对手（子进程）决定，
递归暴走比信息不全更糟。
"""


def _leaf_exceptions(exc: BaseException, *, depth: int = 0) -> list[BaseException]:
    """把 `ExceptionGroup` 拆成里面那些真实异常。

    `BaseExceptionGroup` 是 3.11 才有的，而本仓库 `requires-python >= 3.11`，
    所以这里可以直接用 `except*` 之外的方式判断 —— 用 `isinstance` 而不是
    `except*`，因为我们要的是"拿到列表"而不是"就地处理"。
    """
    if depth >= _MAX_GROUP_DEPTH or not isinstance(exc, BaseExceptionGroup):
        return [exc]
    leaves: list[BaseException] = []
    for inner in exc.exceptions:
        leaves.extend(_leaf_exceptions(inner, depth=depth + 1))
    return leaves


def _describe_exception(exc: BaseException) -> str:
    """把异常写成用户能照着查的一句话。

    单个异常原样写；异常组列出每个内层异常 —— 只报第一层壳的话，
    用户看到的是 `unhandled errors in a TaskGroup`，等于什么都没说。
    """
    leaves = _leaf_exceptions(exc)
    if len(leaves) == 1:
        only = leaves[0]
        return f"{type(only).__name__}: {only}".strip()
    described = "；".join(f"{type(item).__name__}: {item}".strip() for item in leaves)
    return f"{len(leaves)} 个错误：{described}"


class _StderrBuffer:
    """接住服务器 stderr 的最后若干字符，供错误信息引用。

    为什么落到**临时文件**而不是内存里的字符串：`stdio_client` 把 `errlog`
    直接交给 `subprocess.Popen(stderr=...)`，所以它必须是一个**真正的文件对象**
    （要能 `fileno()`）。第一版写了个只有 `write`/`flush` 的纯内存对象，结果
    所有真实连接都失败在 `AttributeError: '_StderrBuffer' object has no attribute
    'fileno'` —— 而纯 mock 的测试完全发现不了这一点。

    用 `os.pread` 读尾巴：子进程往 fd 里写的时候不经过我们的对象，所以
    Python 层的 `tell()` 是不可信的，只能问文件系统现在多大。
    """

    def __init__(self, limit: int = STDERR_TAIL_CHARS) -> None:
        self._limit = max(1, limit)
        self._file = tempfile.TemporaryFile(mode="w+b")

    def write(self, data: str) -> int:
        """协议上要求的 `write`。真正的 stderr 内容由子进程直接写进 fd。"""
        return len(data)

    def flush(self) -> None:
        self._file.flush()

    def fileno(self) -> int:
        return self._file.fileno()

    def close(self) -> None:
        self._file.close()

    def tail(self) -> str:
        try:
            fd = self._file.fileno()
        except (OSError, ValueError):
            return ""
        try:
            size = os.fstat(fd).st_size
            if size <= 0:
                return ""
            start = max(0, size - self._limit)
            raw = os.pread(fd, size - start, start)
        except OSError:
            return ""
        return raw.decode("utf-8", errors="replace").strip()


def _format_seconds(value: float) -> str:
    """秒数的展示。小于 1 秒时不能四舍五入到整数，否则 0.001 会变成「0 秒」。"""
    if value < 1:
        return f"{value:.3f}".rstrip("0").rstrip(".") + " 秒"
    return f"{value:.0f} 秒"


# ------------------------------------------------------------------ 请求封装


@dataclass
class _Request:
    """一次要在 owner task 里执行的调用。"""

    run: Callable[[ClientSession], Awaitable[Any]]
    future: asyncio.Future[Any]

    def fail(self, error: BaseException) -> None:
        if not self.future.done():
            self.future.set_exception(error)


class McpConnection:
    """一台 MCP 服务器的一条连接。

    用法：

        conn = McpConnection(config)
        await conn.open()
        try:
            tools = await conn.list_tools()
            result = await conn.call_tool(tools[0].name, {})
        finally:
            await conn.close()

    也可以 `async with McpConnection(config) as conn:`。
    """

    def __init__(
        self,
        config: McpServerConfig,
        *,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        close_timeout_s: float = CLOSE_TIMEOUT_S,
    ) -> None:
        self._config = config
        self._connect_timeout_s = connect_timeout_s
        self._close_timeout_s = close_timeout_s
        self._stderr = _StderrBuffer()
        self._queue: asyncio.Queue[_Request | None] = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        self._task: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._closed = False
        self._failure: McpError | None = None

    # ------------------------------------------------------------- 只读属性

    @property
    def server_id(self) -> str:
        return self._config.id

    @property
    def label(self) -> str:
        return self._config.label or self._config.id

    @property
    def connected(self) -> bool:
        """连接活着吗（open 成功过、且 owner task 还在跑）。"""
        return (
            self._task is not None
            and not self._task.done()
            and self._ready is not None
            and self._ready.done()
            and self._ready.exception() is None
            and not self._closed
        )

    def stderr_tail(self) -> str:
        """服务器最后说过的几句话（连不上时最有用的东西）。"""
        return self._stderr.tail()

    # -------------------------------------------------------------- 生命周期

    async def open(self) -> None:
        """起 owner task、建连接、完成 MCP 握手。"""
        if self._task is not None:
            raise RuntimeError(f"{self.label} 的连接已经打开过，请新建一个对象")
        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        self._task = loop.create_task(self._owner(), name=f"mcp-{self._config.id}")
        try:
            await asyncio.wait_for(self._ready, timeout=self._connect_timeout_s)
        except TimeoutError as exc:
            await self.close()
            raise McpConnectionError(
                f"{self.label} 在 {_format_seconds(self._connect_timeout_s)} 内没有完成握手",
                detail=self._connection_detail() or "（服务器没有输出任何内容）",
            ) from exc
        except McpError:
            await self.close()
            raise

    async def close(self) -> None:
        """让 owner task 退出，并把队列里没跑完的请求都失败掉。

        幂等：调用两次不会炸，也不会等第二次。
        """
        if self._closed:
            return
        self._closed = True
        task = self._task
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.QueueFull):
                self._queue.put_nowait(None)
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._close_timeout_s)
            except TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            except asyncio.CancelledError:
                task.cancel()
                raise
            except Exception:  # noqa: BLE001 - 关闭失败不该盖住调用方正在处理的错误
                pass
        self._reject_pending(McpConnectionError(f"{self.label} 的连接已关闭"))

    async def __aenter__(self) -> McpConnection:
        await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ---------------------------------------------------------------- 对外调用

    async def list_tools(self) -> list[McpTool]:
        """发现服务器提供的全部工具（会翻完所有分页）。"""
        raw = await self._submit(self._list_all)
        return [
            McpTool(
                name=str(getattr(tool, "name", "")),
                description=str(getattr(tool, "description", "") or ""),
                input_schema=dict(getattr(tool, "inputSchema", None) or {}),
            )
            for tool in raw
        ]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> McpCallResult:
        """调用一个工具。

        `timeout_s` 交给 SDK 的 `read_timeout_seconds`（服务端视野里的超时），
        而不是在外面套 `wait_for` —— 外面套会留下一个「调用方已经放弃、但服务端
        还在跑」的请求，下次同一条连接上就容易读到上一次的残留响应。
        """
        read_timeout = timedelta(seconds=timeout_s) if timeout_s else None
        payload = dict(arguments or {})

        async def run(session: ClientSession) -> Any:
            return await session.call_tool(name, payload, read_timeout_seconds=read_timeout)

        raw = await self._submit(run)
        structured = getattr(raw, "structuredContent", None)
        return McpCallResult(
            ok=not bool(getattr(raw, "isError", False)),
            text=render_content(list(getattr(raw, "content", None) or [])),
            structured=dict(structured) if isinstance(structured, dict) else None,
        )

    # -------------------------------------------------------------- owner 侧

    async def _owner(self) -> None:
        """独占连接的 task：连、握手、然后一直服务队列，直到收到哨兵。"""
        try:
            async with self._streams() as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._resolve_ready()
                    await self._serve(session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 任何失败都要变成可读错误，不能逃出 task
            failure = self._as_connection_error(exc)
            self._failure = failure
        finally:
            # 无论怎么退出，都不能让 ready 或队列里的 future 永远悬着 ——
            # 悬着的 future 会让调用方一直等到自己的上层超时，错误信息全丢。
            error = self._failure or McpConnectionError(f"{self.label} 的连接已结束")
            self._reject_ready(error)
            self._reject_pending(error)

    def _as_connection_error(self, exc: BaseException) -> McpConnectionError:
        reason = _describe_exception(exc)
        return McpConnectionError(
            f"{self.label} 连接失败：{reason}", detail=self._connection_detail()
        )

    def _connection_detail(self) -> str:
        tail = self._stderr.tail()
        if not tail:
            return ""
        lines = tail.splitlines()[-12:]
        return "服务器输出：\n" + "\n".join(f"  {line}" for line in lines)

    def _resolve_ready(self) -> None:
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(None)

    def _reject_ready(self, error: McpError) -> None:
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(error)

    async def _serve(self, session: ClientSession) -> None:
        while True:
            request = await self._queue.get()
            if request is None:
                return
            await self._dispatch(session, request)

    async def _dispatch(self, session: ClientSession, request: _Request) -> None:
        # 调用方已经不关心了（循环层的超时先到），没必要再花服务器的资源。
        if request.future.done():
            return
        try:
            result = await request.run(session)
        except asyncio.CancelledError:
            request.fail(McpToolError(f"{self.label} 的调用被取消"))
            raise
        except Exception as exc:  # noqa: BLE001
            request.fail(
                McpToolError(f"{self.label} 的调用失败：{type(exc).__name__}: {exc}", detail="")
            )
        else:
            if not request.future.done():
                request.future.set_result(result)

    async def _list_all(self, session: ClientSession) -> list[Any]:
        """翻完分页。只取第一页会静默少工具（服务器可以任意分页）。"""
        collected: list[Any] = []
        seen: set[str] = set()
        cursor: str | None = None
        for _page in range(MAX_TOOL_PAGES):
            result = await session.list_tools(cursor)
            for tool in getattr(result, "tools", None) or []:
                name = str(getattr(tool, "name", ""))
                if name in seen:
                    continue
                seen.add(name)
                collected.append(tool)
            cursor = getattr(result, "nextCursor", None)
            if not cursor:
                break
        return collected

    def _reject_pending(self, error: McpError) -> None:
        while True:
            try:
                request = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if request is not None:
                request.fail(error)

    # ---------------------------------------------------------------- 提交侧

    async def _submit(self, run: Callable[[ClientSession], Awaitable[Any]]) -> Any:
        if self._closed:
            raise McpConnectionError(f"{self.label} 的连接已关闭")
        if self._task is None:
            raise McpConnectionError(f"{self.label} 还没有连接，先 open()")
        if self._failure is not None:
            raise self._failure
        future = self._new_future()
        try:
            self._queue.put_nowait(_Request(run, future))
        except asyncio.QueueFull as exc:
            raise McpConnectionError(
                f"{self.label} 的请求队列已满（{QUEUE_MAXSIZE} 个待处理）"
            ) from exc
        return await future

    @staticmethod
    def _new_future() -> asyncio.Future[Any]:
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        # 请求被拒时可能没人 await 这个 future（调用方已经走了），
        # 取一次 exception 让 asyncio 不报 "exception was never retrieved"。
        future.add_done_callback(_consume_exception)
        return future

    # ------------------------------------------------------------------ 传输

    @contextlib.asynccontextmanager
    async def _streams(self) -> AsyncIterator[tuple[Any, Any]]:
        """按配置开传输，统一成 `(read, write)` 两元组。

        HTTP 传输返回的是三元组（第三个是 `get_session_id`），这里不同形态的差别
        不该漏给上层。
        """
        config = self._config
        if config.transport == "stdio":
            params = StdioServerParameters(
                command=config.command,
                args=list(config.args),
                env=dict(config.env) if config.env else None,
            )
            async with stdio_client(params, errlog=cast("TextIO", self._stderr)) as (read, write):
                yield read, write
            return
        async with streamablehttp_client(config.url) as (read, write, _get_session_id):
            yield read, write


def _consume_exception(future: asyncio.Future[Any]) -> None:
    if future.cancelled():
        return
    future.exception()


async def open_connection(
    config: McpServerConfig, *, connect_timeout_s: float = CONNECT_TIMEOUT_S
) -> McpConnection:
    """连上并握手，失败就抛 `McpConnectionError`。成功时连接已可用。"""
    connection = McpConnection(config, connect_timeout_s=connect_timeout_s)
    await connection.open()
    return connection


__all__ = [
    "CLOSE_TIMEOUT_S",
    "CONNECT_TIMEOUT_S",
    "MAX_TOOL_PAGES",
    "QUEUE_MAXSIZE",
    "STDERR_TAIL_CHARS",
    "McpCallResult",
    "McpConnection",
    "McpConnectionError",
    "McpError",
    "McpTool",
    "McpToolError",
    "open_connection",
    "render_content",
]
