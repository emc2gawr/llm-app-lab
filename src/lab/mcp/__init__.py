"""W8-B1：MCP（Model Context Protocol）客户端。

分层与本模块的边界：

    config.py    配置层：`data/mcp-servers.json` 的读写与校验（B1-2）
    client.py    传输层：一个服务器 = 一条连接（stdio / Streamable HTTP）（B1-3）
    manager.py   聚合层：多服务器生命周期 + 工具快照进 ToolRegistry（B1-4）

**为什么这里只 re-export 配置层的名字**：`client.py` / `manager.py` 要 import
`mcp` 这个第三方 SDK，而 `import mcp` 会连带拉起 anyio / httpx-sse / jsonschema
一整串。`lab.paths` 与 `lab.mcp.config` 都是「启动期就要用」的轻量模块（`lab
doctor`、设置页读配置），不能让它们因为一个工具配置就把 SDK 拖进来。

这条约束在 A3 已经被验证过一次：`import lab.paths` 从 1.4 秒降到 0.1 秒靠的就是
「只在函数里 import 重依赖」。所以 `__init__.py` 保持只导出配置层，传输层由
调用方显式 `from lab.mcp.client import ...` —— 也让「谁在用 SDK」在 grep 时一目了然。
"""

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
