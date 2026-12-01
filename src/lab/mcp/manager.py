"""多台 MCP 服务器的生命周期管理，以及把 MCP 工具变成 `ToolSpec`。
工具名必须带 `mcp__{server}__{tool}` 前缀（重名会抛错或静默覆盖）；一台服务器起不来只跳过那一台。
v1 只在连接时发现一次工具，服务器换了工具要重启 `lab serve`。"""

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

#: JSON Schema 基础类型 → Python 类型，只用于生成 `__signature__` 让本地参数校验能跑。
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
    """拼出对上游安全的工具名：OpenAI 只接受 `[A-Za-z0-9_-]{1,64}`，非法字符换成 `_`，超长截断。"""
    raw = tool_name(server_id, remote_name)
    cleaned = _TOOL_NAME_SAFE.sub("_", raw)
    # 前缀一定完整：id 上限 32，`mcp__` + id + `__` 最长 43，还剩 21 个字符给工具名。
    return cleaned[:MAX_TOOL_NAME_LEN]


def _signature_from_schema(schema: dict[str, Any]) -> inspect.Signature | None:
    """把 `inputSchema` 翻成 `inspect.Signature`，让 `ToolRegistry.invoke()` 复用本地参数校验。

    参数缺了 / 多了能在连服务器之前报出来。返回 None 表示翻不成（属性名不是合法标识符、
    或不是 object），调用方退回 `**kwargs` 让服务器自己校验。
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
            # 可选参数给 None 默认值，调用前会再滤掉（见 `_build_handler`）。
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

    和仓库其它工具一致：永远不抛异常，失败也是一种 `ToolResult`；这一层才知道
    stderr 与服务器 id，能给出「哪台服务器、它说了什么」。
    `timeout_s` 原样透传、不补默认值：补了会和注册表那边的预算错位，
    留下「外面已超时放弃、SDK 还在等」的请求，同一连接下次容易读到残留响应。
    """

    async def call(**arguments: Any) -> ToolResult:
        data: dict[str, Any] = {
            "server": connection.server_id,
            "tool": remote_name,
        }
        # 滤掉 None：可选参数在 `__signature__` 上是 default=None，`inspect.bind` 会填 None；
        # 原样发等于显式传 null，服务器侧的 `limit: int = 5` 不接受。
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
        # 服务器说失败时，它给的文字仍要交给模型（那是改参数的唯一依据），只是走 error 通道。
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
    """把一个远端工具变成 `ToolSpec`；`kind` 必须由配置显式给出，不能从工具名猜。"""
    remote_name = str(getattr(remote, "name", ""))
    schema = getattr(remote, "input_schema", None)
    if schema is None:
        schema = getattr(remote, "inputSchema", None)
    parameters = dict(schema) if isinstance(schema, dict) else {}
    if not parameters:
        # 没有 schema 也要给 `{"type": "object"}`：上游要求 parameters 必填，缺了整轮 400。
        parameters = {"type": "object", "properties": {}}

    handler = _build_handler(connection, remote_name, timeout_s=timeout_s)
    signature = _signature_from_schema(parameters)
    if signature is not None:
        cast("Any", handler).__signature__ = signature

    description = str(getattr(remote, "description", "") or "").strip()
    if not description:
        # 空 description 会让模型只靠名字猜用途；至少写清来自哪台服务器。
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
    """所有 MCP 服务器的连接池；生命周期跟着应用走，不是每次请求连一次（`npx` 冷启动要几秒）。"""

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
        # 这里不清 `_diagnostics`：只有 `stop()` 清（start 只在刚构造或 stop 之后被调用）。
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
        """当前可用的 MCP 工具快照（返回新列表，避免调用方改内部状态）。"""
        return list(self._specs)

    def diagnostics(self) -> list[ServerDiagnostic]:
        return list(self._diagnostics)

    async def reload(self) -> None:
        """断开后按当前配置重连（配置变更时用）；`follow_disk` 时必须重新读盘。"""
        if self.follow_disk:
            self.configs = enabled_servers()
        await self.stop()
        await self.start()


def _dedupe_names(specs: Sequence[ToolSpec]) -> list[ToolSpec]:
    """工具名去重。

    会撞的是截断之后（两个超长名字前 64 字符相同）：后者带序号，绝不静默丢掉。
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
    """按当前配置文件造一个管理器（不连接）；不传 `configs` 时 `reload()` 跟着磁盘走。"""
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
