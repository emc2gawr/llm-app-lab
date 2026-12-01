"""MCP 客户端。
config.py 配置读写与校验、client.py 单服务器连接（stdio / Streamable HTTP）、manager.py 多服务器生命周期与工具快照。
这里只 re-export 配置层：client/manager 会拉起 `mcp` SDK，启动期模块不能拖进 SDK。"""

from lab.mcp.config import (
    DEFAULT_TIMEOUT_S,
    SUPPORTED_TRANSPORTS,
    TOOL_NAME_PREFIX,
    McpServerConfig,
    delete,
    enabled_servers,
    get_one,
    load_all,
    load_with_problems,
    mask_url,
    save_all,
    servers_path,
    tool_name,
    upsert,
)

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_TRANSPORTS",
    "TOOL_NAME_PREFIX",
    "McpServerConfig",
    "delete",
    "enabled_servers",
    "get_one",
    "load_all",
    "load_with_problems",
    "mask_url",
    "save_all",
    "servers_path",
    "tool_name",
    "upsert",
]
