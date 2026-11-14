"""多台 MCP 服务器的生命周期管理，以及把 MCP 工具变成 `ToolSpec`。

## 为什么工具名必须带 `mcp__{server}__{tool}` 前缀

两台服务器都可能有叫 `search` 的工具。前缀去掉后有两种下场，都很糟：

* `ToolRegistry.register()` 抛 `ValueError`，**整个应用起不来**；
* 或者某个环节做了"后注册的覆盖前面的"，模型看到 `search`、实际执行另一台的
  `search` —— 这比启动失败难查得多，因为两边的返回长得都像模像样。

所以名字里同时带上服务器 id 和远端工具名。前缀还顺带解决了"AI 一眼看出这个
工具不是我写的"的问题：调试时看轨迹就够。

## 为什么一台服务器挂了只跳过那一台

MCP 服务器绝大多数是 `npx` 起的第三方进程，拉不到包、node 版本不对、连不上
内网网关都是常态。任何一台起不来都让整个 agent 不可用，是把外部依赖的稳定性
当成了自己的可用性。

## 为什么 v1 只在连接时发现一次工具

MCP 有 `tools/list_changed` 通知。实现它需要把变化推给"注册表"，而这条路径
一引入就得处理并发修改（正在跑的循环拿到的是旧快照还是新的？）。v1 不做，
把限制写在这里而不是留个坑：**服务器换了工具要重启 `lab serve`**。
"""

from __future__ import annotations

import asyncio
import inspect
import keyword
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast

from lab.agent.tools import ToolHandler, ToolKind, ToolResult, ToolSpec
from lab.mcp.client import (
    CONNECT_TIMEOUT_S,
    McpConnection,
    McpError,
    open_connection,
)
from lab.mcp.config import McpServerConfig, enabled_servers, tool_name

#: OpenAI 的 function name 上限。超过它上游直接 400，而不是截断。
MAX_TOOL_NAME_LEN: Final[int] = 64
#: 允许出现在工具名里的字符。`/`、空格、中文都会被上游拒绝。
_TOOL_NAME_SAFE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_-]")

#: JSON Schema 基础类型 → Python 类型的映射，只用于生成 `__signature__`
#: 让 `ToolRegistry.invoke()` 的本地参数校验能跑起来。
_SCHEMA_TYPES: Final[dict[str, type]] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


@dataclass(frozen=True)
class ServerDiagnostic:
    """一台服务器的连接结果，给 `lab doctor` 和接口用。"""

    server_id: str
    label: str
    connected: bool
    tool_count: int = 0
    error: str = ""
    detail: str = ""

    def to_public(self) -> dict[str, Any]:
        """不含任何密钥的结构（label 与 id 是配置里本就公开的字段）。"""
        payload: dict[str, Any] = {
            "id": self.server_id,
            "label": self.label,
            "connected": self.connected,
            "tool_count": self.tool_count,
        }
        if self.error:
            payload["error"] = self.error
        if self.detail:
            payload["detail"] = self.detail
        return payload


def safe_tool_name(server_id: str, remote_name: str) -> str:
    """拼出对上游安全的工具名。

    `inputSchema` 里的属性名可以随便写，但**工具名**不行：OpenAI 只接受
    `[A-Za-z0-9_-]{1,64}`，别的字符会让整个请求 400（不是这一个工具失效，
    是这一轮对话整个发不出去）。所以非法字符换成 `_`，超长按前缀截断。
    """
    raw = tool_name(server_id, remote_name)
    cleaned = _TOOL_NAME_SAFE.sub("_", raw)
    # 前缀一定完整活下来：服务器 id 上限 32 字符（`config._ID_RE`），
    # `mcp__` + id + `__` 最长 43，离 64 还有 21 个字符给工具名。
    # 截断只发生在工具名那一部分，所以"看出来是哪台服务器"是成立的。
    return cleaned[:MAX_TOOL_NAME_LEN]


def _signature_from_schema(schema: dict[str, Any]) -> inspect.Signature | None:
    """把 `inputSchema` 翻成 `inspect.Signature`，让本地参数校验能复用。

    为什么值得做：`ToolRegistry.invoke()` 会先用 `inspect.bind` 校验参数，
    参数缺了/多了能**在连服务器之前**报出来（"缺少必需参数 ['query']"），
    而不是花一个子进程往返换回一句服务器侧的报错。

    返回 None 表示"这个 schema 翻不成签名"（属性名不是合法标识符、或者压根
    不是 object），调用方就退回 `**kwargs` 让服务器自己校验。
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return None
    required = schema.get("required")
    required_names = set(required) if isinstance(required, list) else set()

    parameters: list[inspect.Parameter] = []
    for name, sub in properties.items():
        if not isinstance(name, str) or not name.isidentifier() or keyword.iskeyword(name):
            return None
        annotation: Any = None
        if isinstance(sub, dict):
            declared = sub.get("type")
            if isinstance(declared, str):
                annotation = _SCHEMA_TYPES.get(declared)
        if name in required_names:
            parameters.append(
                inspect.Parameter(
                    name, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=annotation
                )
            )
        else:
            # 可选参数一律给 None 默认值：MCP 服务器常把"没传"和"传 null"
            # 当同一件事，而我们这边没传就是没出现在 kwargs 里。
            parameters.append(
                inspect.Parameter(
                    name,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    annotation=None if annotation is None else annotation | None,
                    default=None,
                )
            )
    return inspect.Signature(parameters)


def _build_handler(
    connection: McpConnection, remote_name: str, *, timeout_s: float | None
) -> ToolHandler:
    """把一个远端工具包成 `ToolHandler`。

    约定和仓库里其它工具一致：**永远不抛异常，失败也是一种 `ToolResult`**。
    `invoke()` 虽然也会兜住异常，但那一层只知道异常类型，拿不到 stderr 和
    服务器 id；在这里包一层才能给出"哪台服务器、它说了什么"。

    `timeout_s` 原样透传，**不在这里补默认值**：没配就是 None，SDK 用它自己的
    默认；如果我们补一个 60 而注册表那边的预算是 30（`loop.DEFAULT_TOOL_TIMEOUT_S`），
    就会出现"外面已经超时放弃、SDK 还在等"的请求，同一连接上下一次调用容易
    读到上一个请求的残留响应。
    """

    async def call(**arguments: Any) -> ToolResult:
        data: dict[str, Any] = {
            "server": connection.server_id,
            "tool": remote_name,
        }
        # 去掉值为 None 的参数：可选参数在 `__signature__` 上是 `default=None`，
        # 不传时 `inspect.bind` 也会把它填成 None。原样发给服务器等于显式传了一个
        # `null`，而服务器侧的 `limit: int = 5` 不接受 None —— 明明可以走默认值，
        # 却被我们自己的默认值挡死。
        payload = {key: value for key, value in arguments.items() if value is not None}
        try:
            result = await connection.call_tool(remote_name, payload, timeout_s=timeout_s)
        except McpError as exc:
            message = exc.message if not exc.detail else f"{exc.message}\n{exc.detail}"
            return ToolResult(ok=False, error=message, data=data)
        if result.structured is not None:
            data["structured"] = result.structured
        if result.ok:
            return ToolResult(content=result.text, data=data)
        # 服务器说这次调用失败：它给的文字仍然要交给模型（"未找到匹配的网页"
        # 这种内容是模型改参数的唯一依据），只是要走 error 通道让循环能区分。
        return ToolResult(ok=False, error=result.text, data=data)

    call.__name__ = f"mcp_{connection.server_id}"
    return call


def build_spec(
    connection: McpConnection,
    remote: Any,
    *,
    timeout_s: float | None = None,
    kind: str = "read",
) -> ToolSpec:
    """把一个远端工具变成 `ToolSpec`。

    入参是 `lab.mcp.client.McpTool`（不是 SDK 的 `mcp.types.Tool`）：
    `McpConnection.list_tools()` 已经做过解耦转换，字段叫 `input_schema`。
    这里仍然两种都认（`inputSchema` 是 SDK 的原名），因为测试和将来的
    "直接喂 SDK 对象"都更自然 —— 但**先读 `input_schema`**，那是生产路径。

    `kind` 由调用方从**服务器配置**传进来，不从远端工具名猜：名字里带 `write`
    不代表它真的写东西，而 `kind` 决定 B3 的审批要不要拦。猜错的方向如果是
    "把写当读"，审批就被绕过了 —— 这种错必须由人显式配置，不能由程序推断。
    """
    remote_name = str(getattr(remote, "name", ""))
    schema = getattr(remote, "input_schema", None)
    if schema is None:
        schema = getattr(remote, "inputSchema", None)
    parameters = dict(schema) if isinstance(schema, dict) else {}
    if not parameters:
        # 没有 schema 也要给出 `{"type": "object"}`：上游要求 parameters 必填，
        # 缺了整轮请求 400。
        parameters = {"type": "object", "properties": {}}

    handler = _build_handler(connection, remote_name, timeout_s=timeout_s)
    signature = _signature_from_schema(parameters)
    if signature is not None:
        cast("Any", handler).__signature__ = signature

    description = str(getattr(remote, "description", "") or "").strip()
    if not description:
        # 空 description 会让模型完全靠名字猜用途，猜错的概率很高；
        # 至少把服务器名写进去，模型能据此判断该不该用它。
        description = f"来自 MCP 服务器 {connection.label} 的工具 {remote_name}。"

    return ToolSpec(
        name=safe_tool_name(connection.server_id, remote_name),
        description=description,
        parameters=parameters,
        kind=_normalize_kind(kind),
        handler=handler,
        timeout_s=timeout_s,
    )


def _normalize_kind(value: object) -> ToolKind:
    """把配置里的 `kind` 收窄成 `ToolKind`，非法值一律当 `read`。"""
    if value == "read" or value == "write" or value == "dangerous":
        return value
    return "read"


@dataclass
class McpManager:
    """所有 MCP 服务器的连接池。

    生命周期是"跟着应用走"：启动时连好、关闭时断开。**不是**每次请求连一次 ——
    `npx` 冷启动要几秒到几十秒，放在请求路径里等于每次提问都先卡十秒。
    """

    configs: Sequence[McpServerConfig] = ()
    connect_timeout_s: float = CONNECT_TIMEOUT_S
    #: 配置是否跟着 `mcp-servers.json` 走（`build_manager()` 默认如此）。
    #: 显式 pin 了 `configs` 时为 False —— 那时 `reload()` 只重启这几台。
    follow_disk: bool = False
    _connections: dict[str, McpConnection] = field(default_factory=dict)
    _specs: list[ToolSpec] = field(default_factory=list)
    _diagnostics: list[ServerDiagnostic] = field(default_factory=list)
    _started: bool = False

    async def start(self) -> None:
        """连上所有启用的服务器、发现工具。**幂等**，失败只影响那一台。"""
        if self._started:
            return
        self._started = True
        # 这里**不**清 `_diagnostics`：清空只发生在 `stop()`。
        # `start()` 只在两种状态下被调用 —— 刚构造（诊断本来就是空的）或
        # `stop()` 之后（`stop()` 已经清过）—— 在这里再清一次没有任何路径
        # 能区分出来，只会让人以为有两道防线。
        if not self.configs:
            return
        results = await asyncio.gather(
            *(self._start_one(config) for config in self.configs),
            return_exceptions=False,
        )
        specs: list[ToolSpec] = []
        diagnostics: list[ServerDiagnostic] = []
        for diagnostic, server_specs in results:
            diagnostics.append(diagnostic)
            specs.extend(server_specs)
        self._diagnostics = diagnostics
        self._specs = _dedupe_names(specs)

    async def _start_one(self, config: McpServerConfig) -> tuple[ServerDiagnostic, list[ToolSpec]]:
        try:
            connection = await open_connection(config, connect_timeout_s=self.connect_timeout_s)
        except McpError as exc:
            # 一台起不来不该让其它服务器也不可用，也不该让应用起不来。
            return (
                ServerDiagnostic(
                    server_id=config.id,
                    label=config.label or config.id,
                    connected=False,
                    error=exc.message,
                    detail=exc.detail,
                ),
                [],
            )
        except Exception as exc:  # noqa: BLE001 —— 配置之外的意外也要隔离在这一台
            return (
                ServerDiagnostic(
                    server_id=config.id,
                    label=config.label or config.id,
                    connected=False,
                    error=f"{type(exc).__name__}: {exc}",
                ),
                [],
            )

        try:
            tools = await connection.list_tools()
        except McpError as exc:
            await connection.close()
            return (
                ServerDiagnostic(
                    server_id=config.id,
                    label=config.label or config.id,
                    connected=False,
                    error=exc.message,
                    detail=exc.detail,
                ),
                [],
            )

        self._connections[config.id] = connection
        specs = [
            build_spec(connection, tool, timeout_s=config.timeout_s, kind=config.kind)
            for tool in tools
        ]
        return (
            ServerDiagnostic(
                server_id=config.id,
                label=config.label or config.id,
                connected=True,
                tool_count=len(specs),
            ),
            specs,
        )

    async def stop(self) -> None:
        """断开所有连接。幂等，单台失败不影响其它台。"""
        connections = list(self._connections.values())
        self._connections.clear()
        self._specs = []
        # 诊断也一起清：stop 之后没有任何一台是「连着」的，留着就是假状态。
        self._diagnostics = []
        self._started = False
        for connection in connections:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001 —— 关闭失败不该阻止其它连接关闭
                continue

    def tool_specs(self) -> list[ToolSpec]:
        """当前可用的 MCP 工具快照。

        返回**新列表**而不是内部那个：调用方（`build_default_registry`）会把它们
        注册进一个每请求一份的注册表，让它拿到内部列表就给了它改我们的机会。
        """
        return list(self._specs)

    def diagnostics(self) -> list[ServerDiagnostic]:
        return list(self._diagnostics)

    async def reload(self) -> None:
        """断开后按当前配置重连（配置变更时用）。

        **从磁盘读的配置要重新读一次**，否则界面新增一台服务器后这里等于
        「断开再从启动时那份旧列表重连」，新那台永远连不上，而接口还会报
        成功。只重连不重读是这里最容易犯的错，因为重连本身看起来完全正常。
        """
        if self.follow_disk:
            self.configs = enabled_servers()
        await self.stop()
        await self.start()


def _dedupe_names(specs: Sequence[ToolSpec]) -> list[ToolSpec]:
    """工具名去重。

    两台服务器的 id 不同时不会撞；会撞的是**截断之后**：两个超长名字前 64 个
    字符相同。撞了就让后者带序号，并且**绝不静默丢掉** —— 丢掉的话模型会以为
    那个工具不存在。
    """
    seen: dict[str, int] = {}
    result: list[ToolSpec] = []
    for spec in specs:
        name = spec.name
        if name in seen:
            seen[name] += 1
            candidate = _with_suffix(name, seen[name])
            while candidate in seen:
                seen[name] += 1
                candidate = _with_suffix(name, seen[name])
            name = candidate
        seen[name] = 1
        result.append(spec if name == spec.name else _renamed(spec, name))
    return result


def _with_suffix(name: str, index: int) -> str:
    suffix = f"_{index}"
    return name[: MAX_TOOL_NAME_LEN - len(suffix)] + suffix


def _renamed(spec: ToolSpec, name: str) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=spec.description,
        parameters=spec.parameters,
        kind=spec.kind,
        handler=spec.handler,
        timeout_s=spec.timeout_s,
    )


def build_manager(configs: Sequence[McpServerConfig] | None = None) -> McpManager:
    """按当前配置文件造一个管理器（不连接）。

    不传 `configs` 时记住「跟着磁盘走」：这样 `reload()` 会重新读
    `mcp-servers.json`，界面上增删的服务器立刻生效。传了 `configs` 就维持
    「只重连这几台」的语义 —— 显式给了一份列表，再偷偷去读文件会否定调用方
    的意图（测试尤其需要这种确定性）。
    """
    if configs is None:
        return McpManager(configs=list(enabled_servers()), follow_disk=True)
    return McpManager(configs=list(configs))


__all__ = [
    "MAX_TOOL_NAME_LEN",
    "McpManager",
    "ServerDiagnostic",
    "build_manager",
    "build_spec",
    "safe_tool_name",
]
