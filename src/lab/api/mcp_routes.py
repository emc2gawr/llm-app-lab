"""W8-F2：MCP 服务器的读写接口 + 连通性探测。

为什么独立成 `register_mcp_routes(app)`：照 `register_provider_routes` /
`register_settings_routes` 的既定模式，`create_app()` 里只加一行。

四条设计约束：

1. **GET 永不回传明文 env**。`McpServerConfig.to_public()` 只给 `env_keys` 与
   `env_hints`（末四位），url 里的凭据也打码。前端渲染成 `TAVILY_API_KEY=…3456`，
   用户能认出「填过哪个」但拿不回原文。
2. **PATCH 里 `env` 缺省 = 不改，传 `{}` = 清空**。这是唯一的粒度：env 是一个整体
   替换的字典，没法做「只改某一个键」而不先把原文读出来 —— 而原文我们绝不回传。
   有意的摩擦，与 provider 的 `api_key` 同一条理由。
3. **写操作之后立刻 reload 运行中的管理器**。`app.state.mcp_manager` 是启动时按
   当时的配置建的；不 reload 的话「界面里加了服务器，对话里还是看不到那批工具」，
   只能重启进程。reload 失败不阻断写操作 —— 配置已经落盘了，失败原因会以
   diagnostic 的形式回到响应里。
4. **探测是一条独立的 POST，不是 GET**。它真的会拉起一个 node 子进程（stdio）或
   发一次 HTTP 握手，有外部副作用，也不该被任何中间层缓存。

错误码为什么不直接用 `ConfigError`：它在 `api/errors.py` 里映射成 **500**，语义是
「服务端配置坏了」。而界面里填错一个 command 是用户输入问题，必须是 422；重名是
409；找不到是 404。三个都单独建类，而不是在路由里 `raise HTTPException` —— 后者
会绕开统一错误体，前端就得为这几个接口写第二套错误解析。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Path, Request, status
from pydantic import BaseModel, Field

from lab import audit
from lab.api.auth import require_token
from lab.core.errors import AppError, ConfigError
from lab.mcp import config as mc
from lab.mcp.config import McpServerConfig

#: 探测时等握手的最长时间。给 30 秒而不是 `CONNECT_TIMEOUT_S` 的 60：
#: 这是在界面上「点了按钮在转圈」，超过半分钟用户会以为卡死了。
_PROBE_TIMEOUT_S = 30.0


class McpServerInputError(AppError):
    """用户填的 MCP 服务器字段不合法（传输方式、命令、env 键名）。"""

    code = "invalid_mcp_server"


class McpServerConflictError(AppError):
    """同 id 的 MCP 服务器已存在。"""

    code = "mcp_server_conflict"


class McpServerNotFoundError(AppError):
    """按 id 找不到 MCP 服务器。"""

    code = "mcp_server_not_found"


class McpServerIn(BaseModel):
    """新建 MCP 服务器的请求体。

    `env` 里放密钥：**只写不读**，保存后 GET 只回末四位。
    """

    id: str = Field(description="服务器标识，会拼进工具名 mcp__{id}__{tool}")
    label: str = Field(default="", description="显示名；留空用 id")
    transport: str = Field(default="stdio", description="stdio 或 http")
    command: str = Field(default="", description="stdio 要启动的可执行文件，例如 npx")
    args: list[str] = Field(default_factory=list, description="传给它进程的参数")
    env: dict[str, str] = Field(
        default_factory=dict, description="额外环境变量；密钥放这里，永不回传明文"
    )
    url: str = Field(default="", description="http 传输的地址")
    enabled: bool = Field(default=True, description="关掉之后这台的工具不注册给模型")
    kind: str = Field(default="read", description="工具分级：read / write / dangerous")
    timeout_s: float | None = Field(default=None, description="单次调用超时；留空用默认值")


class McpServerPatch(BaseModel):
    """PATCH 请求体：所有字段可选，只改传了的。

    `env` 的语义特殊：`None`（不传）= 不动；`{}` = 清空；非空字典 = 整体替换。
    """

    label: str | None = None
    transport: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    enabled: bool | None = None
    kind: str | None = None
    timeout_s: float | None = None


class ProbeResponse(BaseModel):
    """一次连通性探测的结果。`ok` 为假时 `error` 一定有话说。"""

    ok: bool
    tools: list[str] = Field(default_factory=list, description="发现到的远端工具名")
    error: str | None = None
    detail: str | None = None


def _validate(config: McpServerConfig) -> None:
    """跑 `config.validate()`，但把 `ConfigError`（→500）翻成 422。

    校验责任留在 `config.py`：它不知道调用方是命令行、`lab doctor` 还是 HTTP 路由。
    翻译责任交给知道的那一层。
    """
    try:
        config.validate()
    except ConfigError as exc:
        raise McpServerInputError(exc.message, detail=exc.detail) from exc


def _require(server_id: str) -> McpServerConfig:
    config = mc.get_one(server_id)
    if config is None:
        raise McpServerNotFoundError(f"MCP 服务器不存在: {server_id}")
    return config


def _diagnostics_by_id(request: Request) -> dict[str, dict[str, Any]]:
    """把运行中管理器的诊断结果按 id 摊平。

    没有管理器（应用没走 lifespan，比如某些测试）时返回空字典，而不是让整个
    列表接口 500 —— 配置管理不该依赖「运行时连接是否建起来了」。
    """
    manager = getattr(request.app.state, "mcp_manager", None)
    if manager is None:
        return {}
    try:
        return {item.server_id: item.to_public() for item in manager.diagnostics()}
    except Exception:  # pragma: no cover - 诊断读取失败不该拖垮配置列表
        return {}


async def _reload_quietly(request: Request) -> str | None:
    """写操作之后让运行中的管理器重新连一遍。

    返回 `None` 表示成功或没有管理器；返回字符串表示 reload 抛了什么 ——
    调用方把它放进响应里，而不是让写操作失败：配置已经落盘了。
    """
    manager = getattr(request.app.state, "mcp_manager", None)
    if manager is None:
        return None
    try:
        await manager.reload()
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def register_mcp_routes(app: FastAPI) -> None:
    """把 `/admin/mcp-servers` 一组接口挂到应用上。"""

    @app.get(
        "/admin/mcp-servers",
        tags=["admin"],
        summary="MCP 服务器列表（env 只回末四位）",
        dependencies=[Depends(require_token)],
    )
    def list_mcp_servers(request: Request) -> dict[str, Any]:
        configs, problems = mc.load_with_problems()
        live = _diagnostics_by_id(request)
        servers: list[dict[str, Any]] = []
        for config in configs:
            item = config.to_public()
            # 运行时状态附在同一个对象上，前端一次请求就能画出「配了几台、哪台连上了」。
            item["diagnostic"] = live.get(config.id)
            servers.append(item)
        return {
            "servers": servers,
            # 文件级问题（整个 json 坏了 / 某条记录坏了）单独给一栏，
            # 它不属于任何一台服务器，塞进 servers 里任一项都会误导。
            "problems": problems,
            "transports": sorted(mc.SUPPORTED_TRANSPORTS),
            "kinds": sorted(mc.SUPPORTED_KINDS),
            "max_servers": mc.MAX_SERVERS,
            "default_timeout_s": mc.DEFAULT_TIMEOUT_S,
            "config_path": str(mc.servers_path()),
        }

    @app.post(
        "/admin/mcp-servers",
        status_code=status.HTTP_201_CREATED,
        tags=["admin"],
        summary="新增 MCP 服务器",
        dependencies=[Depends(require_token)],
    )
    async def create_mcp_server(payload: McpServerIn, request: Request) -> dict[str, Any]:
        existing, _ = mc.load_with_problems()
        if len(existing) >= mc.MAX_SERVERS:
            raise McpServerInputError(
                f"最多只能配 {mc.MAX_SERVERS} 个 MCP 服务器",
                detail="先删掉不用的再新增",
            )
        config = McpServerConfig(
            id=payload.id.strip(),
            label=payload.label,
            transport=payload.transport,
            command=payload.command,
            args=list(payload.args),
            env=dict(payload.env),
            url=payload.url,
            enabled=payload.enabled,
            kind=payload.kind,
            # None 表示「用默认值」，所以交给 validate() 之前的构造函数先落默认。
            timeout_s=payload.timeout_s if payload.timeout_s is not None else mc.DEFAULT_TIMEOUT_S,
        )
        _validate(config)
        # 先校验再查重：id 格式错时报「格式不对」比报「已存在」更有用。
        # 查重必须在 upsert 之前 —— 它遇到同 id 是整体替换，放过去会把已有配置
        # （含它的 env 密钥）悄悄覆盖掉。
        if mc.get_one(config.id) is not None:
            raise McpServerConflictError(
                f"MCP 服务器已存在: {config.id}",
                detail="要改它请用 PATCH，或先删除再重建",
            )
        mc.upsert(config)
        reload_error = await _reload_quietly(request)
        fields = sorted(payload.model_fields_set)
        audit.record(
            "config.change",
            outcome="ok",
            target=config.id,
            detail=(
                f"新增 MCP 服务器 {config.id}（字段：{'、'.join(fields)}）"
                if fields
                else f"新增 MCP 服务器 {config.id}（无字段）"
            ),
            # env 里可能装着 API 密钥：只记「这次带没带 env」，字段名之外一律不记值。
            data={"fields": fields, "env": "set" if config.env else "unchanged"},
        )
        return {"server": config.to_public(), "reload_error": reload_error}

    @app.patch(
        "/admin/mcp-servers/{server_id}",
        tags=["admin"],
        summary="修改 MCP 服务器（env 不传=不改，传 {} =清空）",
        dependencies=[Depends(require_token)],
    )
    async def update_mcp_server(
        payload: McpServerPatch,
        request: Request,
        server_id: Annotated[str, Path(description="MCP 服务器 id")],
    ) -> dict[str, Any]:
        existing = _require(server_id)
        merged = McpServerConfig(
            id=existing.id,
            label=payload.label if payload.label is not None else existing.label,
            transport=payload.transport if payload.transport is not None else existing.transport,
            command=payload.command if payload.command is not None else existing.command,
            args=list(payload.args) if payload.args is not None else list(existing.args),
            # `None` 与空字典在这里是两个意思：前者「别动我的密钥」，后者「清空」。
            env=dict(payload.env) if payload.env is not None else dict(existing.env),
            url=payload.url if payload.url is not None else existing.url,
            enabled=payload.enabled if payload.enabled is not None else existing.enabled,
            kind=payload.kind if payload.kind is not None else existing.kind,
            timeout_s=(payload.timeout_s if payload.timeout_s is not None else existing.timeout_s),
            created_at=existing.created_at,
        )
        _validate(merged)
        mc.upsert(merged)
        reload_error = await _reload_quietly(request)
        fields = sorted(payload.model_fields_set)
        audit.record(
            "config.change",
            outcome="ok",
            target=merged.id,
            detail=(
                f"修改 MCP 服务器 {merged.id}（字段：{'、'.join(fields)}）"
                if fields
                else f"修改 MCP 服务器 {merged.id}（空提交）"
            ),
            # env 的三种语义（不传/空字典/非空）在这里压成两档：
            # 「动了 env」与「没动 env」。具体值不进审计。
            data={"fields": fields, "env": "set" if payload.env is not None else "unchanged"},
        )
        return {"server": merged.to_public(), "reload_error": reload_error}

    @app.delete(
        "/admin/mcp-servers/{server_id}",
        tags=["admin"],
        summary="删除 MCP 服务器",
        dependencies=[Depends(require_token)],
    )
    async def delete_mcp_server(
        request: Request,
        server_id: Annotated[str, Path(description="MCP 服务器 id")],
    ) -> dict[str, Any]:
        if not mc.delete(server_id):
            raise McpServerNotFoundError(f"MCP 服务器不存在: {server_id}")
        reload_error = await _reload_quietly(request)
        audit.record(
            "config.change",
            outcome="ok",
            target=server_id,
            detail=f"删除 MCP 服务器 {server_id}",
            data={"fields": []},
        )
        return {"deleted": server_id, "reload_error": reload_error}

    @app.post(
        "/admin/mcp-servers/{server_id}/probe",
        response_model=ProbeResponse,
        tags=["admin"],
        summary="试连这台服务器，把发现到的工具名报回来",
        dependencies=[Depends(require_token)],
    )
    async def probe_mcp_server(
        server_id: Annotated[str, Path(description="MCP 服务器 id")],
    ) -> ProbeResponse:
        """真起一次连接，问一遍工具列表，然后关掉。

        为什么用已保存的配置而不是请求体里现传的：env 里的密钥只写不读，
        前端手上没有原文，让它回传只会逼我们多开一条「回传明文」的路。
        所以界面上的流程是「先保存，再测试」—— 保存不会因为连不上而失败，
        连不上只是这条诊断里的一个失败项。
        """
        config = _require(server_id)
        if not config.enabled:
            return ProbeResponse(ok=False, error="这台服务器被停用了（enabled=false）")

        # 函数内 import：`lab.api.main` 在 `lab doctor` / `lab init` 里也会被
        # import 进来，顶层拉 mcp SDK 会拖慢那两个命令的启动。
        from lab.mcp.client import McpConnectionError, McpError, open_connection

        connection = None
        try:
            connection = await open_connection(config, connect_timeout_s=_PROBE_TIMEOUT_S)
            tools = await connection.list_tools()
            return ProbeResponse(ok=True, tools=sorted(tool.name for tool in tools))
        except McpConnectionError as exc:
            return ProbeResponse(ok=False, error=exc.message, detail=exc.detail or None)
        except McpError as exc:
            return ProbeResponse(ok=False, error=exc.message, detail=exc.detail or None)
        except Exception as exc:
            return ProbeResponse(ok=False, error=f"{type(exc).__name__}: {exc}")
        finally:
            # 必须在 finally 里关：这台服务器是一个 node 子进程，
            # 「点了测试但没关掉」会攒孤儿进程，而探测恰恰是最常被点的按钮。
            if connection is not None:
                try:
                    await connection.close()
                except Exception:  # pragma: no cover - 关失败不影响探测结论
                    pass


__all__ = [
    "McpServerConflictError",
    "McpServerIn",
    "McpServerInputError",
    "McpServerNotFoundError",
    "McpServerPatch",
    "ProbeResponse",
    "register_mcp_routes",
]
