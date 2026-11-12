"""W8-B1-2：MCP 服务器的**运行期配置层**（`data/mcp-servers.json` 的读写与校验）。

为什么落 JSON 而不是数据库 —— 和 `providers/store.py` 同一个理由，这里不重复：
这是**配置**不是业务数据，没有外键、没有事务、没有并发写；一个 JSON 文件可以
手工打开看、手工备份、手工改回。同样被 `.gitignore` 排除的后果是：`env` 里的
密钥不会跟着 `git add .` 进版本库。

和 providers 层的差别只有一条：**校验必须更严格**。provider 配错会在第一次
请求时报错（用户当场看见），MCP 服务器配错的表现是「工具列表里就是少了几个
工具」——看起来一切正常。所以本模块把「配了却没生效」的常见写法全部挡在校验里，
宁可让保存失败，也不要让一个服务器安静地不出现在工具列表里：

- `transport` 说 `stdio` 却给了 `url`（用户以为在连 HTTP，实际根本没读那个字段）
- `transport` 说 `http` 却给了 `command`（反之亦然）
- `env` 的键名不是合法环境变量名（`my-key`、`1KEY`、带空格的键在子进程里根本
  不存在，但服务照起，只是拿不到 key）。注意**大小写不在这里拦**：`path` 与
  `PATH` 在 POSIX 上是两个变量、在 Windows 上是同一个，我们无法区分「本想写
  PATH 打错了」和「真的要一个叫 path 的变量」，只能放过
- 拼错字段名（`timeout_seconds`、`arg`、`environment`）：未知字段一律拒绝。
  容忍未知字段的后果是「写了但没生效」，而用户会以为已经配好了。

密钥是**明文**落盘，威胁模型与 `.env` / `providers.json` 完全一致（同一台机器、
同一个 OS 用户）。防线还是三条：**不进版本库**、**不回传浏览器**（`to_public()`
把 `env` 的值和 `url` 里的凭据打码）、**不进日志**（本模块不打印任何值）。

为什么 `to_public()` 要连 `url` 一起打码：MCP 的 HTTP 服务器通常把密钥放在
query string（`https://mcp.example.com/mcp?apiKey=sk-xxx`）或 basic auth 的
userinfo 里，只打码 `env` 等于把同一把钥匙从后门漏出去。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lab.core.errors import ConfigError
from lab.paths import app_data_dir
from lab.providers.store import key_hint

#: 工具名的统一前缀。拼接结果形如 `mcp__tavily__search`。
#:
#: 为什么必须带服务器前缀（这是本节最容易写错的一处）：两个搜索服务器各有一个
#: 名为 `search` 的工具，不带前缀时 `ToolRegistry.register` 会因重名抛
#: `ValueError`（`agent/tools.py` 已有该校验），整个注册表造不出来；如果那时
#: 有人「顺手」改成后者覆盖前者，就会**静默地只用一个服务器的工具**，用户在
#: 界面上完全看不出少了什么。
TOOL_NAME_PREFIX = "mcp__"

#: server id 的格式：小写字母开头，之后小写字母 / 数字 / 连字符，最长 32。
#:
#: **故意不允许下划线**：工具名是 `mcp__{id}__{tool}`，如果 id 里能出现 `_`，
#: 那么 `(id="a__b", tool="c")` 和 `(id="a", tool="b__c")` 能拼出同一个名字。
#: id 不含下划线之后，「第一个 `__` 就是 id 的结尾」永远成立。
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

#: 环境变量的合法名字（POSIX 与 Windows 的交集）。
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: 当前支持的传输方式。`http` 指 MCP 的 Streamable HTTP（不是老的 SSE 传输）。
SUPPORTED_TRANSPORTS: frozenset[str] = frozenset({"stdio", "http"})

#: 工具的风险分级，沿用 `agent/tools.py` 的 `ToolKind`。MCP 工具无法自动判断
#: 读写，所以默认 `read`，由用户在配置里显式覆盖。
SUPPORTED_KINDS: frozenset[str] = frozenset({"read", "write", "dangerous"})

#: 一个服务器最多挂多少个参数 / 环境变量（防手滑粘贴一整份大配置）。
MAX_ARGS = 64
MAX_ENV_VARS = 32

#: 单个参数 / 值 / 命令的长度上限。挡住「把整个文件粘进 env」这类误操作。
MAX_STRING_LEN = 8192

#: 一个配置里最多多少个服务器。超过这个数量，右键菜单式的工具列表本身就没法用了。
MAX_SERVERS = 32

#: 超时上下限（秒）。下限 1 秒是因为再小连进程都起不来；上限 10 分钟是因为
#: 再长就等于「这个工具不会返回了」，让用户早点看到超时反而更有用。
MIN_TIMEOUT_S = 1.0
MAX_TIMEOUT_S = 600.0

#: 没写 `timeout_s` 时用的值。MCP 工具经常要起子进程（`npx` 冷启动 10 秒以上）
#: 或者等远端调度，30 秒这种「给本地函数用」的预算不够，而 `loop.py` 的
#: `DEFAULT_TOOL_TIMEOUT_S = 30.0` 就是那个本地预算。
DEFAULT_TIMEOUT_S = 60.0

#: 配置里允许出现的字段。多一个都算错（见模块 docstring 第三条）。
_KNOWN_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "label",
        "transport",
        "command",
        "args",
        "env",
        "url",
        "enabled",
        "kind",
        "timeout_s",
        "created_at",
    }
)


def servers_path() -> Path:
    """运行期数据目录下的 `mcp-servers.json`（见 `lab.paths.app_data_dir`）。

    仍然是**函数**而不是模块级常量：测试靠 monkeypatch 这个名字指向 tmp_path
    来隔离，常量就替换不掉了。
    """
    return app_data_dir() / "mcp-servers.json"


def tool_name(server_id: str, tool: str) -> str:
    """拼出注册表里的工具名：`mcp__tavily__search`。

    单独一个函数而不是各处手写 f-string：这个名字的格式是**跨模块契约**
    （`manager.py` 注册、日志里回放、前端工具卡片显示都依赖它），改格式时
    应该只有一个地方要改。
    """
    return f"{TOOL_NAME_PREFIX}{server_id}__{tool}"


def mask_url(url: str) -> str:
    """把 `url` 里的凭据打码：query string 整个隐藏，userinfo 的密码隐藏。

    `https://mcp.example.com/mcp`            -> 原样
    `https://mcp.example.com/mcp?apiKey=xxx` -> `https://mcp.example.com/mcp?…`
    `https://user:pw@host/mcp`               -> `https://user:…@host/mcp`
    """
    masked = url
    rest_of_url = masked.split("://", 1)[-1]
    if "@" in rest_of_url:
        scheme, _, rest = masked.partition("://")
        userinfo, _, host = rest.partition("@")
        user, sep, _secret = userinfo.partition(":")
        # `sep` 为空说明只有用户名、没有密码，那不算凭据，原样留着。
        if sep:
            masked = f"{scheme}://{user}:…@{host}"
    base, sep, _query = masked.partition("?")
    return f"{base}?…" if sep else masked


@dataclass
class McpServerConfig:
    """一个 MCP 服务器。`env` 的值只存在于服务端内存/文件，永不进响应。"""

    id: str
    label: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    enabled: bool = True
    kind: str = "read"
    timeout_s: float = DEFAULT_TIMEOUT_S
    created_at: int = 0

    def validate(self) -> None:
        """校验并规范化；不合法就抛 `ConfigError`（路由层会翻成 400）。"""
        if not isinstance(self.id, str) or not _ID_RE.match(self.id):
            raise ConfigError(
                "MCP 服务器 ID 不合法",
                detail="以小写字母开头，只能包含小写字母、数字和连字符（不能有下划线），最长 32 位",
            )
        if not isinstance(self.transport, str) or self.transport not in SUPPORTED_TRANSPORTS:
            raise ConfigError(
                f"不支持的传输方式: {self.transport}",
                detail=f"目前只支持：{', '.join(sorted(SUPPORTED_TRANSPORTS))}",
            )
        # 先 strip 再判空：`"   "` 是 truthy，`(label or id)` 会让「全是空格」的
        # label 变成空串，而不是回落到 id。
        self.label = (self.label or "").strip()[:64] or self.id
        if self.transport == "stdio":
            self._validate_stdio()
        else:
            self._validate_http()
        if not isinstance(self.kind, str) or self.kind not in SUPPORTED_KINDS:
            raise ConfigError(
                f"不支持的工具分级: {self.kind}",
                detail=f"可选：{', '.join(sorted(SUPPORTED_KINDS))}",
            )
        self.timeout_s = _validated_timeout(self.timeout_s)
        if not self.created_at:
            self.created_at = int(time.time())

    def _validate_stdio(self) -> None:
        self.command = self.command.strip()
        if not self.command:
            raise ConfigError(
                "stdio 服务器缺少 command",
                detail="stdio 传输需要写清要启动的可执行文件，例如 command: npx",
            )
        if len(self.command) > MAX_STRING_LEN:
            raise ConfigError("command 过长", detail=f"{len(self.command)} 字符")
        if self.url.strip():
            # 这一条是「静默不连」的典型来源：用户在界面上填了 URL、以为在连
            # HTTP 服务，但 transport 还是默认的 stdio，程序去起一个空命令。
            raise ConfigError(
                "stdio 服务器不应该填 url",
                detail="要连 HTTP 服务器请把 transport 改成 http；stdio 只读 command / args",
            )
        self.url = ""
        self._validate_args()
        self._validate_env()

    def _validate_http(self) -> None:
        self.url = self.url.strip()
        if not self.url:
            raise ConfigError(
                "http 服务器缺少 url",
                detail="http 传输需要写清服务器地址，例如 url: https://mcp.example.com/mcp",
            )
        if not self.url.startswith(("http://", "https://")):
            raise ConfigError("url 必须以 http:// 或 https:// 开头", detail=self.url)
        if " " in self.url or len(self.url) > MAX_STRING_LEN:
            raise ConfigError("url 不合法", detail=self.url)
        if isinstance(self.command, str) and self.command.strip():
            raise ConfigError(
                "http 服务器不应该填 command",
                detail="要起本地进程请把 transport 改成 stdio；http 只读 url",
            )
        # http 传输没有子进程，`args` 与 `env` 无处可用。留着它们只会让用户
        # 以为「我配的环境变量应该生效了」；MCP 的 HTTP 认证写在 url 里。
        if self.args or self.env:
            raise ConfigError(
                "http 服务器不支持 args / env",
                detail="http 传输不启动子进程，没有可传的进程参数与环境变量；"
                "认证请写进 url（MCP 常见做法是 query string）",
            )
        self.command = ""
        self.args = []
        self.env = {}

    def _validate_args(self) -> None:
        if not isinstance(self.args, list):
            raise ConfigError("args 必须是字符串数组", detail=type(self.args).__name__)
        if len(self.args) > MAX_ARGS:
            raise ConfigError(f"参数数量过多: {len(self.args)}", detail=f"最多 {MAX_ARGS} 个")
        cleaned: list[str] = []
        for arg in self.args:
            if not isinstance(arg, str):
                raise ConfigError("args 里每一项都必须是字符串", detail=repr(arg)[:80])
            if len(arg) > MAX_STRING_LEN:
                raise ConfigError("单个参数过长", detail=f"{len(arg)} 字符")
            # 不 strip：参数的空白可能是它的一部分（`--pattern "a b"`）。
            cleaned.append(arg)
        self.args = cleaned

    def _validate_env(self) -> None:
        if not isinstance(self.env, dict):
            raise ConfigError("env 必须是字符串到字符串的对象", detail=type(self.env).__name__)
        if len(self.env) > MAX_ENV_VARS:
            raise ConfigError(f"环境变量过多: {len(self.env)}", detail=f"最多 {MAX_ENV_VARS} 个")
        cleaned: dict[str, str] = {}
        for key, value in self.env.items():
            if not isinstance(key, str) or not _ENV_KEY_RE.match(key):
                # `my-key` / `1KEY` 这类名字在子进程里根本不存在（`env` 是
                # `dict[str, str]`，畸形键在 exec 前后行为还不一致），但服务器
                # 照起，只是拿不到密钥 —— 这种「配了但不生效」必须拦在这里。
                raise ConfigError(
                    f"环境变量名不合法: {key!r}",
                    detail="只能是字母、数字、下划线，且不能以数字开头（大小写敏感）",
                )
            if not isinstance(value, str):
                raise ConfigError(
                    f"环境变量 {key} 的值必须是字符串",
                    detail=f"拿到的是 {type(value).__name__}"
                    "（数字也要加引号，否则 JSON 里的 123 会变成 int）",
                )
            if len(value) > MAX_STRING_LEN:
                raise ConfigError(f"环境变量 {key} 的值过长", detail=f"{len(value)} 字符")
            cleaned[key] = value
        self.env = cleaned

    def to_public(self) -> dict[str, Any]:
        """给浏览器的形态：**没有明文密钥**，env 的值和 url 里的凭据都打码。"""
        return {
            "id": self.id,
            "label": self.label,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env_keys": sorted(self.env),
            "env_hints": {key: key_hint(value) for key, value in sorted(self.env.items())},
            "has_env": bool(self.env),
            "url": mask_url(self.url),
            "enabled": self.enabled,
            "kind": self.kind,
            "timeout_s": self.timeout_s,
            "created_at": self.created_at,
        }

    def to_file(self) -> dict[str, Any]:
        """落盘的形态：含明文 `env` 与原始 `url`。"""
        return {
            "id": self.id,
            "label": self.label,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "url": self.url,
            "enabled": self.enabled,
            "kind": self.kind,
            "timeout_s": self.timeout_s,
            "created_at": self.created_at,
        }


def _validated_timeout(raw: object) -> float:
    """`timeout_s` 的校验。单独一个函数是因为它同时被 `validate()` 与 `_coerce` 用。"""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ConfigError("timeout_s 必须是数字", detail=repr(raw)[:40])
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError("timeout_s 必须是数字", detail=repr(raw)[:40]) from exc
    if value != value:  # NaN：任何比较都返回 False，会静默关掉超时保护
        raise ConfigError("timeout_s 不能是 NaN", detail=repr(raw))
    if not MIN_TIMEOUT_S <= value <= MAX_TIMEOUT_S:
        raise ConfigError(
            f"timeout_s 超出范围: {value:g}",
            detail=f"必须在 {MIN_TIMEOUT_S:g} 到 {MAX_TIMEOUT_S:g} 秒之间",
        )
    return value


def _coerce_bool(raw: object, default: bool) -> tuple[bool, str | None]:
    """`enabled` 的宽容解析：JSON 里写成 `"false"` 时 `bool("false")` 是 True。"""
    if raw is None:
        return default, None
    if isinstance(raw, bool):
        return raw, None
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True, None
        if lowered in {"false", "0", "no"}:
            return False, None
    return default, f"enabled 必须是 true / false，拿到 {raw!r}"


def _coerce_created_at(raw: object) -> tuple[int, str | None]:
    if raw is None:
        return 0, None
    # bool 是 int 的子类：`"created_at": true` 会变成 1，看着像时间戳但其实是笔误。
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return 0, f"created_at 必须是整数，拿到 {raw!r}"
    try:
        return int(raw), None
    except (TypeError, ValueError):
        return 0, f"created_at 必须是整数，拿到 {raw!r}"


def _coerce(raw: object) -> tuple[McpServerConfig | None, str | None]:
    """把一条 JSON 记录变成 `(配置, None)`；坏记录返回 `(None, 原因)`。

    为什么容忍坏记录：手改文件时多一个逗号、把 `false` 写成 `"false"` 是常态。
    整份文件读不出来等于**所有** MCP 服务器一起消失，用户会以为「界面把我的
    配置吃了」。所以逐条降级，并把原因带出去（`load_with_problems`）。
    """
    if not isinstance(raw, dict):
        return None, f"不是一个对象（拿到 {type(raw).__name__}）"
    unknown = sorted(set(raw) - _KNOWN_KEYS)
    if unknown:
        # 拼错字段名的后果是「写了但没生效」，而用户以为已经配好。
        return None, f"不认识的字段：{', '.join(unknown)}"
    server_id = raw.get("id")
    if not isinstance(server_id, str) or not server_id:
        return None, "缺少 id"
    args_raw = raw.get("args")
    env_raw = raw.get("env")
    enabled, enabled_problem = _coerce_bool(raw.get("enabled"), True)
    if enabled_problem is not None:
        return None, enabled_problem
    created_at, created_problem = _coerce_created_at(raw.get("created_at"))
    if created_problem is not None:
        return None, created_problem
    config = McpServerConfig(
        id=server_id,
        label=str(raw.get("label") or ""),
        transport=str(raw.get("transport") or "stdio"),
        command=str(raw.get("command") or ""),
        # 非 list / 非 dict 的原始值原样传下去，让 `_validate_args` /
        # `_validate_env` 报出准确的原因（而不是在这里静默当成空）。
        args=(args_raw if args_raw is not None else []),
        env=(env_raw if env_raw is not None else {}),
        url=str(raw.get("url") or ""),
        enabled=enabled,
        kind=str(raw.get("kind") or "read"),
        timeout_s=raw.get("timeout_s", DEFAULT_TIMEOUT_S),
        created_at=created_at,
    )
    try:
        config.validate()
    except ConfigError as exc:
        return None, exc.message
    return config, None


def _describe(raw: object) -> str:
    """给坏记录一个能定位的短名字（有 id 用 id，否则问号由调用方补序号）。"""
    if isinstance(raw, dict):
        server_id = raw.get("id")
        if isinstance(server_id, str) and server_id:
            return server_id
    return "?"


def load_with_problems() -> tuple[list[McpServerConfig], list[str]]:
    """读全部服务器，同时把**坏记录的原因**带出来（`lab doctor` 与设置页用）。

    文件不存在 = `([], [])`（首次启动的正常状态，不是错误）。
    文件整体损坏 = `([], ["…不是合法 JSON…"])` —— 这时候必须说出来，否则用户
    看到的是一个空列表，会以为自己的配置被删了。
    """
    path = servers_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"读不了 {path.name}：{type(exc).__name__}: {exc}"]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [], [f"{path.name} 不是合法 JSON：{exc.msg}（第 {exc.lineno} 行）"]
    if not isinstance(data, dict):
        return [], [f"{path.name} 的顶层应该是一个对象"]
    raw_items = data.get("servers")
    if not isinstance(raw_items, list):
        return [], [f"{path.name} 里缺少 servers 数组"]
    result: list[McpServerConfig] = []
    problems: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_items, start=1):
        config, reason = _coerce(item)
        if config is None:
            problems.append(f"第 {index} 个服务器（{_describe(item)}）被跳过：{reason}")
            continue
        if config.id in seen:
            # 重名会让 `ToolRegistry` 里的工具名撞车；保留第一个，说清原因。
            problems.append(f"第 {index} 个服务器（{config.id}）被跳过：ID 重复")
            continue
        seen.add(config.id)
        result.append(config)
    if len(result) > MAX_SERVERS:
        problems.append(f"服务器数量超过 {MAX_SERVERS} 个，只保留前 {MAX_SERVERS} 个")
        result = result[:MAX_SERVERS]
    return result, problems


def load_all() -> list[McpServerConfig]:
    """读全部合法服务器；坏记录静默跳过（要看原因用 `load_with_problems`）。"""
    return load_with_problems()[0]


def save_all(servers: list[McpServerConfig]) -> None:
    """原子写回整份文件（0600）。

    调用前**必须**已经 `validate()`：这里不做二次校验。理由和 providers 层一致
    —— 校验属于入口（HTTP 路由）的责任，落盘函数只负责把已确认过的数据写下去。
    """
    path = servers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "servers": [s.to_file() for s in servers]}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    # 先改权限再改名：改名之后到 chmod 之间有个窗口，别人可能读到 0644 的文件。
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        # Windows / 挂载盘可能不支持 POSIX 权限位。这不是致命错误：
        # 文件仍然只有本用户能写到（父目录权限挡着），只是组/其他用户可读。
        pass
    os.replace(tmp, path)


def get_one(server_id: str) -> McpServerConfig | None:
    for config in load_all():
        if config.id == server_id:
            return config
    return None


def upsert(config: McpServerConfig) -> None:
    """新建或整体替换一个服务器。调用前必须已经 `validate()`。"""
    servers = load_all()
    for index, existing in enumerate(servers):
        if existing.id == config.id:
            servers[index] = config
            break
    else:
        servers.append(config)
    save_all(servers)


def delete(server_id: str) -> bool:
    """删掉一个服务器；返回是否真的删到了。"""
    servers = load_all()
    remaining = [s for s in servers if s.id != server_id]
    if len(remaining) == len(servers):
        return False
    save_all(remaining)
    return True


def enabled_servers() -> list[McpServerConfig]:
    """启用的服务器，按文件里的顺序（用户手工排的顺序就是他心里的顺序）。"""
    return [s for s in load_all() if s.enabled]


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "MAX_ARGS",
    "MAX_ENV_VARS",
    "MAX_SERVERS",
    "MAX_STRING_LEN",
    "MAX_TIMEOUT_S",
    "MIN_TIMEOUT_S",
    "SUPPORTED_KINDS",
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
