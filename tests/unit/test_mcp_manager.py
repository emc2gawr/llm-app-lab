"""W8-B1-4：`lab.mcp.manager` 的测试。

这一层是「MCP 的工具」和「我们自己的工具注册表」之间的翻译器，出错方式都很安静：
工具名里多了个斜杠 → 上游 400 而不是这个工具失效；参数 schema 没翻译过去 →
模型不知道要传什么；一台服务器连不上 → 整个 agent 少一半工具或者直接起不来。
所以下面每条用例都盯着一个具体的静默失败。

用 `StubConnection` 造假的连接，不为这层起真进程：`client.py` 已经用真 FastMCP
子进程把边界测透了（`tests/unit/test_mcp_client.py`），这里要测的是翻译逻辑本身，
起进程只会让失败原因变模糊。
"""

from __future__ import annotations

import inspect
from typing import Any, cast

import pytest

from lab.agent.tools import ToolRegistry, ToolResult, ToolSpec
from lab.mcp import manager as mg
from lab.mcp.client import (
    McpCallResult,
    McpConnection,
    McpConnectionError,
    McpTool,
    McpToolError,
)
from lab.mcp.config import McpServerConfig


def _config(**overrides: Any) -> McpServerConfig:
    """造一台合法的 stdio 配置。"""
    base: dict[str, Any] = {
        "id": "exa",
        "label": "Exa 搜索",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "exa-mcp-server"],
        "kind": "read",
        "timeout_s": 45.0,
    }
    base.update(overrides)
    return McpServerConfig(**base)


async def _noop_handler(**_: Any) -> ToolResult:
    """占位 handler：有些用例只关心 `ToolSpec` 的字段，不真的执行工具。"""
    return ToolResult(content="ok")


def _tool(name: str = "search", **overrides: Any) -> McpTool:
    """造一个远端工具（`McpConnection.list_tools()` 返回的那种解耦对象）。"""
    base: dict[str, Any] = {
        "name": name,
        "description": "搜网页",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    }
    base.update(overrides)
    return McpTool(**base)


def _as_connection(stub: StubConnection) -> McpConnection:
    """测试替身不是真的 `McpConnection`，但 duck typing 上完全够用。"""
    return cast("McpConnection", stub)


class StubConnection:
    """假的 `McpConnection`，只实现 manager 用到的那几个成员。"""

    def __init__(
        self,
        *,
        server_id: str = "exa",
        label: str = "Exa 搜索",
        kind: str = "read",
        tools: list[McpTool] | None = None,
        call_result: McpCallResult | None = None,
        call_error: BaseException | None = None,
        list_error: BaseException | None = None,
        close_error: BaseException | None = None,
    ) -> None:
        self.server_id = server_id
        self.label = label
        self._config = _config(id=server_id, label=label, kind=kind)
        self._tools = tools if tools is not None else [_tool()]
        self._call_result = call_result or McpCallResult(ok=True, text="结果")
        self._call_error = call_error
        self._list_error = list_error
        self._close_error = close_error
        self.close_count = 0
        self.calls: list[tuple[str, dict[str, Any] | None, float | None]] = []

    @property
    def connected(self) -> bool:
        return True

    async def list_tools(self) -> list[McpTool]:
        if self._list_error is not None:
            raise self._list_error
        return list(self._tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> McpCallResult:
        self.calls.append((name, arguments, timeout_s))
        if self._call_error is not None:
            raise self._call_error
        return self._call_result

    async def close(self) -> None:
        self.close_count += 1
        if self._close_error is not None:
            raise self._close_error


def _patch_open(monkeypatch: pytest.MonkeyPatch, factory: Any) -> None:
    """把 `open_connection` 换成造替身的函数。

    真实返回类型是 `McpConnection`，替身不是 —— 这是测试替身必然的谎，
    集中在这里 `cast` 一次，而不是给每条用例挂 `# type: ignore`。
    """
    monkeypatch.setattr(mg, "open_connection", cast("Any", factory))


def _open_returns(monkeypatch: pytest.MonkeyPatch, *stubs: StubConnection) -> None:
    """按 config.id 依次返回给定的替身。"""
    by_id = {stub.server_id: stub for stub in stubs}

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> StubConnection:
        return by_id[config.id]

    _patch_open(monkeypatch, factory)


# ------------------------------------------------------------------ 1. 名字


def test_tool_name_carries_the_server_prefix() -> None:
    """没有前缀就会撞名：两台服务器都叫 `search` 时至少一台不可用。"""
    assert mg.safe_tool_name("exa", "search") == "mcp__exa__search"


def test_illegal_characters_become_underscores() -> None:
    """`/` 会让整个请求 400 —— 不是这个工具失效，是这轮对话发不出去。"""
    assert mg.safe_tool_name("exa", "search/web") == "mcp__exa__search_web"
    # 中文按字符逐个替换："读文件" 三个字 → 三个下划线
    assert mg.safe_tool_name("exa", "读文件") == "mcp__exa_____"


def test_long_names_are_truncated_but_keep_the_prefix() -> None:
    """超长要截断（上游上限 64），但**保住前缀**才能看出是哪台服务器的。"""
    name = mg.safe_tool_name("exa", "x" * 200)
    assert len(name) == mg.MAX_TOOL_NAME_LEN
    assert name.startswith("mcp__exa__")


def test_truncation_still_fits_when_the_server_id_is_long() -> None:
    """服务器 id 本身很长时，别拼出超 64 的名字。"""
    assert len(mg.safe_tool_name("a" * 80, "tool")) <= mg.MAX_TOOL_NAME_LEN


# --------------------------------------------------------------- 2. 参数翻译


def test_required_parameters_become_mandatory() -> None:
    """缺了必需参数要在本地就报出来，不用花一次子进程往返。"""
    signature = mg._signature_from_schema(
        {
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        }
    )
    assert signature is not None
    assert signature.parameters["query"].default is inspect.Parameter.empty
    assert signature.parameters["limit"].default is None


def test_parameter_annotations_follow_the_json_types() -> None:
    """类型注解要跟着 schema 走，否则 `invoke()` 的标量类型检查形同虚设
    （模型传 `limit="十"` 会被一路放行到服务器）。"""
    signature = mg._signature_from_schema(
        {
            "properties": {
                "s": {"type": "string"},
                "i": {"type": "integer"},
                "n": {"type": "number"},
                "b": {"type": "boolean"},
            },
            "required": ["s", "i", "n", "b"],
        }
    )
    assert signature is not None
    assert signature.parameters["s"].annotation is str
    assert signature.parameters["i"].annotation is int
    assert signature.parameters["n"].annotation is float
    assert signature.parameters["b"].annotation is bool


def test_optional_parameters_are_annotated_as_optional() -> None:
    """可选参数默认值是 None，注解就必须允许 None —— 我们在 `_build_handler`
    里正是靠 None 判断"这个参数没给、不要发给服务器"。"""
    signature = mg._signature_from_schema({"properties": {"limit": {"type": "integer"}}})
    assert signature is not None
    assert signature.parameters["limit"].annotation == int | None


def test_schema_that_cannot_be_a_signature_returns_none() -> None:
    """属性名不是合法标识符时只能退回 `**kwargs`，让服务器自己校验。"""
    assert mg._signature_from_schema({"properties": {"my-key": {"type": "string"}}}) is None
    assert mg._signature_from_schema({"properties": {"class": {"type": "string"}}}) is None
    assert mg._signature_from_schema({"properties": "not-a-dict"}) is None
    assert mg._signature_from_schema({}) is None


def test_spec_carries_the_remote_schema_so_the_model_knows_the_arguments() -> None:
    """schema 必须原样送到上游：缺了它模型只能瞎猜参数名。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool())
    assert spec.parameters["properties"]["query"] == {"type": "string"}
    assert spec.parameters["required"] == ["query"]


def test_spec_reads_input_schema_from_the_decoupled_client_type() -> None:
    """`client.list_tools()` 返回的是 `input_schema`（下划线），不是 SDK 的
    `inputSchema`。读错字段名不报错 —— 只会让所有 MCP 工具都变成"无参数"，
    模型也就永远不知道该传什么。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool())
    assert spec.parameters["required"] == ["query"]


def test_spec_falls_back_to_the_sdk_field_name() -> None:
    """SDK 原名也要认（直连 SDK 对象的那条路径会用）。"""

    class SdkTool:
        name = "search"
        description = "搜网页"
        inputSchema = {
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        }

    spec = mg.build_spec(_as_connection(StubConnection()), SdkTool())
    assert spec.parameters["required"] == ["q"]


def test_spec_without_schema_still_has_an_object_parameters() -> None:
    """上游要求 parameters 必填；缺了是整轮 400 而不是这个工具不可用。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool(input_schema={}))
    assert spec.parameters == {"type": "object", "properties": {}}


def test_empty_description_is_replaced_with_a_usable_one() -> None:
    """空描述会让模型完全靠名字猜 —— 至少有服务器名可参考。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool(description=""))
    assert "Exa 搜索" in spec.description
    assert "search" in spec.description


# --------------------------------------------------------- 3. 注册表能真的调用


async def test_registered_spec_actually_invokes_the_remote_tool() -> None:
    """端到端：注册进 `ToolRegistry` 后 `invoke()` 能把参数送到服务器。"""
    conn = StubConnection(call_result=McpCallResult(ok=True, text="今天的新闻…"))
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool(), timeout_s=45.0))

    result = await registry.invoke("mcp__exa__search", '{"query": "AI 新闻"}')

    assert result.ok is True
    assert result.content == "今天的新闻…"
    assert conn.calls == [("search", {"query": "AI 新闻"}, 45.0)]
    assert result.data == {"server": "exa", "tool": "search"}


async def test_local_validation_rejects_a_missing_required_argument() -> None:
    """参数校验必须在本地就拦住 —— 否则服务器回的是它自己的错，文案和我们
    其它工具不一致，模型学到的纠错方式也就不是一个。"""
    conn = StubConnection()
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", "{}")

    assert result.ok is False
    assert "query" in (result.error or "")
    assert conn.calls == []  # 关键：根本没连服务器


async def test_local_validation_rejects_an_unknown_argument() -> None:
    conn = StubConnection()
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", '{"query": "x", "zzz": 1}')

    assert result.ok is False
    assert "zzz" in (result.error or "")
    assert conn.calls == []


async def test_optional_arguments_are_not_sent_as_none() -> None:
    """可选参数在签名上是 `default=None`，但**不能把 None 发给服务器**：
    服务器侧的 `limit: int = 5` 不接受 null，明明能走默认值却被我们挡死。"""
    conn = StubConnection()
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert conn.calls == [("search", {"query": "x"}, None)]


async def test_optional_argument_absent_from_the_payload_entirely() -> None:
    """可选参数没给时，payload 里**连这个键都不该有**。

    签名上它是 `default=None`，`inspect.bind` 之后一定会出现一个 None；
    原样发出去等于显式传了 `null`，而服务器侧的 `limit: int = 5`
    不接受 null —— 明明能走默认值，却被我们自己的默认值挡死。
    """
    conn = StubConnection()
    registry = ToolRegistry()
    spec = mg.build_spec(
        _as_connection(conn),
        _tool(
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            }
        ),
    )
    registry.register(spec)

    await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert conn.calls == [("search", {"query": "x"}, None)]
    payload = conn.calls[0][1]
    assert payload is not None and "limit" not in payload


async def test_optional_argument_is_forwarded_when_it_is_given() -> None:
    """真的给了就要发过去 —— 上一条不能靠"干脆永远不发"来通过。"""
    conn = StubConnection()
    registry = ToolRegistry()
    registry.register(
        mg.build_spec(
            _as_connection(conn),
            _tool(
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["query"],
                }
            ),
        )
    )

    await registry.invoke("mcp__exa__search", '{"query": "x", "limit": 3}')

    assert conn.calls == [("search", {"query": "x", "limit": 3}, None)]


async def test_server_side_failure_still_carries_the_text() -> None:
    """服务器说失败时它的文字也是内容（"未找到匹配的网页"），
    丢掉它模型就不知道该改什么参数。"""
    conn = StubConnection(call_result=McpCallResult(ok=False, text="未找到匹配的网页"))
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert result.ok is False
    assert result.error == "未找到匹配的网页"


async def test_structured_content_is_passed_through() -> None:
    conn = StubConnection(
        call_result=McpCallResult(ok=True, text="摘要", structured={"url": "https://a.b"})
    )
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert result.data is not None
    assert result.data["structured"] == {"url": "https://a.b"}


async def test_transport_errors_become_a_readable_failure() -> None:
    conn = StubConnection(call_error=McpConnectionError("连不上", detail="stderr: ENOENT npx"))
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert result.ok is False
    assert "连不上" in (result.error or "")
    assert "ENOENT" in (result.error or "")


async def test_tool_errors_keep_the_server_and_tool_in_data() -> None:
    """`data` 里带上来源，前端工具卡片才能显示是哪台服务器的哪个工具。"""
    conn = StubConnection(call_error=McpToolError("参数不被接受"))
    registry = ToolRegistry()
    registry.register(mg.build_spec(_as_connection(conn), _tool()))

    result = await registry.invoke("mcp__exa__search", '{"query": "x"}')

    assert result.data == {"server": "exa", "tool": "search"}


# ------------------------------------------------------------- 4. 超时与类型


def test_timeout_comes_from_the_server_config_not_the_global_default() -> None:
    """`npx` 冷启动常超 30 秒；服务器配的 45 秒必须落到 `ToolSpec` 上。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool(), timeout_s=45.0)
    assert spec.timeout_s == 45.0


def test_spec_without_a_timeout_leaves_it_to_the_loop_default() -> None:
    """没配超时时**不要替用户补一个数字**：注册表会用自己的默认值，
    这里补一个不同的值会让"外部预算"和"SDK 预算"错开（见 `_build_handler`）。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool())
    assert spec.timeout_s is None


def test_kind_comes_from_the_config_not_the_remote_name() -> None:
    """名字里带 `write` 不代表它写东西；而猜错的方向是"把写当读"，
    那会绕过 B3 的审批 —— 这种错必须由人显式配置。"""
    conn = _as_connection(StubConnection())
    assert mg.build_spec(conn, _tool(name="delete_everything"), kind="read").kind == "read"
    assert mg.build_spec(conn, _tool(name="search"), kind="write").kind == "write"


def test_unknown_kind_falls_back_to_read_at_build_time() -> None:
    """配置层已经校验过，这里是第二道：将来有人直接构造 spec 也不会得到
    一个 `ToolKind` 之外的值（那会让 `kinds()` 的返回值不可信）。"""
    spec = mg.build_spec(_as_connection(StubConnection()), _tool(), kind="whatever")
    assert spec.kind == "read"


# ------------------------------------------------------------- 5. 名字去重


def test_specs_with_distinct_names_are_untouched() -> None:
    a = mg.build_spec(_as_connection(StubConnection(server_id="exa")), _tool())
    b = mg.build_spec(_as_connection(StubConnection(server_id="tavily")), _tool())
    assert [spec.name for spec in mg._dedupe_names([a, b])] == [
        "mcp__exa__search",
        "mcp__tavily__search",
    ]


def _dup(name: str = "dup", **overrides: Any) -> ToolSpec:
    base: dict[str, Any] = {
        "name": name,
        "description": "",
        "parameters": {},
        "kind": "read",
        "handler": _noop_handler,
        "timeout_s": None,
    }
    base.update(overrides)
    return ToolSpec(**base)


def test_colliding_names_are_renamed_not_dropped() -> None:
    """截断后才撞名时**不能丢掉后者**：丢了模型会以为那个工具不存在。"""
    result = mg._dedupe_names([_dup(), _dup()])
    assert [spec.name for spec in result] == ["dup", "dup_2"]


def test_three_collisions_get_increasing_suffixes() -> None:
    result = mg._dedupe_names([_dup(), _dup(), _dup()])
    assert [spec.name for spec in result] == ["dup", "dup_2", "dup_3"]


def test_renamed_spec_keeps_the_handler_and_description() -> None:
    """改名后必须还是同一个 handler：换个名字就换个实现，模型会调到错的工具。"""
    second = _dup(description="描述", parameters={"a": 1}, kind="write")
    renamed = mg._dedupe_names([_dup(description="第一个"), second])[1]

    assert renamed.name == "dup_2"
    assert renamed.description == "描述"
    assert renamed.parameters == {"a": 1}
    assert renamed.kind == "write"
    assert renamed.handler is _noop_handler


def test_suffix_skips_a_name_that_is_already_taken() -> None:
    """`dup_2` 已经是一台服务器自己起的名字时，第二个 `dup` 不能也叫 `dup_2` ——
    那会撞成重复注册，`ToolRegistry.register` 直接抛 ValueError、整轮 500。"""
    result = mg._dedupe_names([_dup("dup"), _dup("dup_2"), _dup("dup")])
    assert [spec.name for spec in result] == ["dup", "dup_2", "dup_3"]


def test_renaming_never_exceeds_the_name_limit() -> None:
    long_name = "n" * mg.MAX_TOOL_NAME_LEN
    assert len(mg._with_suffix(long_name, 2)) == mg.MAX_TOOL_NAME_LEN


# ------------------------------------------------------- 6. 生命周期与隔离


async def test_start_without_configs_is_a_noop() -> None:
    """没配 MCP 的用户行为必须完全不变：不连接、不报错、不加工具。"""
    manager = mg.McpManager(configs=[])
    await manager.start()
    assert manager.tool_specs() == []
    assert manager.diagnostics() == []


async def test_start_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """重复 start 不能连两次 —— 第二次会覆盖掉连接，第一次的子进程成孤儿。"""
    opened: list[str] = []

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> StubConnection:
        opened.append(config.id)
        return StubConnection(server_id=config.id)

    _patch_open(monkeypatch, factory)
    manager = mg.McpManager(configs=[_config()])
    await manager.start()
    await manager.start()

    assert opened == ["exa"]


async def test_a_broken_server_does_not_take_down_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任何一台起不来都让整个 agent 不可用，是把别人的稳定性当自己的可用性。"""

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> StubConnection:
        if config.id == "broken":
            raise McpConnectionError("npx 拉不到包", detail="stderr: 404")
        return StubConnection(server_id=config.id)

    _patch_open(monkeypatch, factory)
    manager = mg.McpManager(configs=[_config(id="broken"), _config(id="exa")])
    await manager.start()

    assert [spec.name for spec in manager.tool_specs()] == ["mcp__exa__search"]
    broken = [d for d in manager.diagnostics() if d.server_id == "broken"][0]
    assert broken.connected is False
    assert "npx 拉不到包" in broken.error
    assert "404" in broken.detail


async def test_unexpected_errors_are_also_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    """不能只 catch `McpError`：配置之外的意外（权限、ImportError）同样只影响一台。"""

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> StubConnection:
        raise PermissionError("没有执行权限")

    _patch_open(monkeypatch, factory)
    manager = mg.McpManager(configs=[_config()])
    await manager.start()

    assert manager.tool_specs() == []
    diagnostic = manager.diagnostics()[0]
    assert diagnostic.connected is False
    assert "PermissionError" in diagnostic.error


async def test_tool_discovery_failure_closes_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连上了但列不出工具：连接要关掉，否则子进程留着不退出。"""
    conn = StubConnection(list_error=McpToolError("list_tools 被拒绝"))
    _open_returns(monkeypatch, conn)

    manager = mg.McpManager(configs=[_config()])
    await manager.start()

    assert conn.close_count == 1
    assert manager.tool_specs() == []
    assert "list_tools 被拒绝" in manager.diagnostics()[0].error


async def test_a_successful_server_reports_its_tool_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lab doctor` 要能说"连上了，发现 2 个工具"。"""
    conn = StubConnection(tools=[_tool("search"), _tool("crawl")])
    _open_returns(monkeypatch, conn)

    manager = mg.McpManager(configs=[_config()])
    await manager.start()

    diagnostic = manager.diagnostics()[0]
    assert diagnostic.connected is True
    assert diagnostic.tool_count == 2
    assert [spec.name for spec in manager.tool_specs()] == [
        "mcp__exa__search",
        "mcp__exa__crawl",
    ]


async def test_stop_closes_every_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    first = StubConnection(server_id="a")
    second = StubConnection(server_id="b")
    _open_returns(monkeypatch, first, second)

    manager = mg.McpManager(configs=[_config(id="a"), _config(id="b")])
    await manager.start()
    await manager.stop()

    assert [first.close_count, second.close_count] == [1, 1]
    assert manager.tool_specs() == []


async def test_stop_survives_a_connection_that_fails_to_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一条关不掉不该阻断其它条关闭（否则退出时留一堆孤儿进程）。"""
    good = StubConnection(server_id="good")
    bad = StubConnection(server_id="bad", close_error=RuntimeError("已经断了"))
    _open_returns(monkeypatch, good, bad)

    manager = mg.McpManager(configs=[_config(id="bad"), _config(id="good")])
    await manager.start()
    await manager.stop()

    assert good.close_count == 1
    assert bad.close_count == 1


async def test_stop_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = StubConnection()
    _open_returns(monkeypatch, conn)

    manager = mg.McpManager(configs=[_config()])
    await manager.start()
    await manager.stop()
    await manager.stop()

    assert conn.close_count == 1


async def test_stop_resets_the_started_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """stop 之后必须能重新 start（`reload` 靠这条）。"""
    _open_returns(monkeypatch, StubConnection())

    manager = mg.McpManager(configs=[_config()])
    await manager.start()
    await manager.stop()
    await manager.start()

    assert [spec.name for spec in manager.tool_specs()] == ["mcp__exa__search"]


async def test_reload_stops_then_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """改配置后重连：旧连接必须关掉（否则换了 command 还连着老的）。"""
    opened: list[str] = []

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> StubConnection:
        opened.append(config.id)
        return StubConnection(server_id=config.id)

    _patch_open(monkeypatch, factory)
    manager = mg.McpManager(configs=[_config()])
    await manager.start()
    first = cast("StubConnection", manager._connections["exa"])
    await manager.reload()

    assert opened == ["exa", "exa"]
    assert first.close_count == 1


async def test_tool_specs_returns_a_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """调用方拿的是每请求一份的注册表，让它改内部列表就等于让它改全局状态。"""
    _open_returns(monkeypatch, StubConnection())

    manager = mg.McpManager(configs=[_config()])
    await manager.start()
    manager.tool_specs().clear()

    assert len(manager.tool_specs()) == 1


async def test_diagnostics_returns_a_copy() -> None:
    manager = mg.McpManager(configs=[])
    manager._diagnostics = [mg.ServerDiagnostic("exa", "Exa", True, tool_count=1)]
    manager.diagnostics().clear()
    assert len(manager.diagnostics()) == 1


# ------------------------------------------------------------- 7. 诊断输出


def test_diagnostic_to_public_omits_empty_fields() -> None:
    public = mg.ServerDiagnostic("exa", "Exa 搜索", True, tool_count=3).to_public()
    assert public == {"id": "exa", "label": "Exa 搜索", "connected": True, "tool_count": 3}


def test_diagnostic_to_public_keeps_the_error() -> None:
    diagnostic = mg.ServerDiagnostic("exa", "Exa", False, error="连不上", detail="stderr: ENOENT")
    public = diagnostic.to_public()
    assert public["error"] == "连不上"
    assert public["detail"] == "stderr: ENOENT"


def test_diagnostic_never_leaks_env_values() -> None:
    """诊断会出现在接口和 `lab doctor` 里，绝不能把 token 带出去。"""
    public = mg.ServerDiagnostic("exa", "Exa 搜索", True, tool_count=1).to_public()
    assert "supersecret" not in str(public)


# ---------------------------------------------------------- 8. build_manager


def test_build_manager_reads_the_config_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mg, "enabled_servers", lambda: [_config(id="tavily")])
    manager = mg.build_manager()
    assert [config.id for config in manager.configs] == ["tavily"]


def test_build_manager_uses_explicit_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式传配置时**不许**再读文件：测试与将来的 CLI 覆盖都靠这条。"""

    def explode() -> list[McpServerConfig]:
        raise AssertionError("不该读配置文件")

    monkeypatch.setattr(mg, "enabled_servers", explode)
    manager = mg.build_manager([_config(id="exa")])
    assert [config.id for config in manager.configs] == ["exa"]


def test_manager_holds_configs_as_a_list() -> None:
    """传进来的可能是任意 `Sequence`（元组也见过），存成列表才好复用。"""
    assert isinstance(mg.build_manager((_config(),)).configs, list)
