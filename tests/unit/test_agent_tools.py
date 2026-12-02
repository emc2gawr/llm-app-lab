"""W7-M2：工具注册表与内置工具测试（不联网、不连库）。

只测「错了会静默出错」的地方，四个核心行为：

1. `calculate` 的白名单确实挡住了代码注入 —— 这是唯一一个接收模型任意字符串
   并交给解释器相关组件处理的工具，写错一行就是 RCE。
2. 未知工具名返回 `ok=False` 而不是抛异常 —— 抛出去整轮变 500，模型没有自纠错机会。
3. 坏 JSON 经 json_repair 兜底 —— `arguments` 是模型生成的字符串，实测会出单引号。
4. 内置工具集合只含真实实现 —— 演示用的工单 / 设备 mock 已移除。
"""

from __future__ import annotations

import pytest

from lab.agent.tools import (
    MAX_TOOL_RESULT_CHARS,
    CalculateError,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    build_default_registry,
    build_parameters_schema,
    evaluate_expression,
    format_number,
)

# ------------------------------------------------------------------ 待办清单装配


def test_todo_write_schema_is_not_generated_from_annotations() -> None:
    """`todo_write` 的 schema 是手写的。

    注解只能推出 `list[dict[str, Any]]` 的"数组"这一层 —— `items` 与 `enum`
    全都会丢，模型于是不知道每项该写什么。这条断言同时钉住两件事：
    `parameters=` 覆盖入口生效了、**没有**退化成 `build_parameters_schema`。
    """
    registry = build_default_registry()
    spec = next(item for item in registry.specs() if item["function"]["name"] == "todo_write")
    params = spec["function"]["parameters"]
    assert "items" in params["properties"]["todos"]
    assert params["properties"]["todos"]["items"]["properties"]["status"]["enum"] == [
        "pending",
        "in_progress",
        "completed",
    ]


def test_dict_annotation_falls_back_to_a_plain_object() -> None:
    """裸 `dict` 注解 → `{"type": "object"}`，**不是** `{"type": "string"}`。

    `_schema_for_annotation` 以前把所有认不出的注解都退化成 string，`dict`
    也在里面。那是个真缺口：模型会收到"这个参数是字符串"，然后传
    `"{\"a\": 1}"` 而不是对象，校验时才炸。
    """
    registry = ToolRegistry()

    @registry.tool(name="demo", description="demo")
    async def demo(mapping: dict[str, int]) -> ToolResult:
        return ToolResult(content=str(mapping))

    spec = registry.specs()[0]
    assert spec["function"]["parameters"]["properties"]["mapping"] == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }


# ------------------------------------------------------------------ 安全计算器


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("1 + 2", 3.0),
        ("(100 - 80) / 80 * 100", 25.0),
        ("2 ** 10", 1024.0),
        ("-3 + 5", 2.0),
        ("7 // 2", 3.0),
        ("7 % 3", 1.0),
        ("1.5 * 2", 3.0),
        ("  12 / 4  ", 3.0),
    ],
)
def test_evaluate_expression_allows_arithmetic(expression: str, expected: float) -> None:
    assert evaluate_expression(expression) == pytest.approx(expected)


@pytest.mark.parametrize(
    "expression",
    [
        # 属性访问 + 双下划线：`eval` 时代最经典的逃逸入口，这里连语法节点都不认。
        "().__class__.__bases__[0].__subclasses__()",
        # 名字解析：`_NAME` 节点不在白名单里，任何变量名都过不去。
        "__import__('os').system('echo hi')",
        "open('/etc/passwd').read()",
        # 函数调用节点本身就被拒，不管调什么。
        "abs(-1)",
        # 下标、字典、列表字面量都不认。
        "[1, 2][0]",
        # 字符串常量：`ast.Constant` 分支只放行 int | float。
        "'a' * 3",
        # 布尔值：`True` 是 int 子类，但不该被当成数字参与运算。
        "True + 1",
        # 赋值/语句在 mode="eval" 的解析阶段就失败。
        "x = 1",
        "import os",
        # 语法错误。
        "1 +",
    ],
)
def test_evaluate_expression_rejects_code_injection(expression: str) -> None:
    with pytest.raises(CalculateError):
        evaluate_expression(expression)


def test_evaluate_expression_guards_resource_abuse() -> None:
    """三个上界：长度、幂底数、幂指数。都是「小输入换大资源」的攻击面。"""
    with pytest.raises(CalculateError, match="太长"):
        evaluate_expression("1+" * 200 + "1")
    with pytest.raises(CalculateError, match="幂运算超出安全范围"):
        evaluate_expression("2 ** 999999999")
    with pytest.raises(CalculateError, match="幂运算超出安全范围"):
        evaluate_expression("999999 ** 2")


def test_evaluate_expression_rejects_division_by_zero() -> None:
    with pytest.raises(CalculateError, match="除数不能为 0"):
        evaluate_expression("1 / 0")
    with pytest.raises(CalculateError, match="算式不能为空"):
        evaluate_expression("   ")


def test_format_number_drops_trailing_zeros() -> None:
    assert format_number(3.0) == "3"
    assert format_number(25.5) == "25.5"
    # 二进制浮点的经典值：展示层截断到 6 位就行，不做四舍五入修正。
    assert format_number(0.30000000000000004) == "0.3"


async def test_calculate_tool_reports_error_as_result() -> None:
    """失败也是 `ToolResult`，并且带上 `ToolError:` 前缀 —— 模型靠它识别异常。"""
    registry = build_default_registry()
    result = await registry.invoke("calculate", {"expression": "1 / 0"})
    assert result.ok is False
    assert result.error is not None
    assert result.to_tool_message().startswith("ToolError:")

    good = await registry.invoke("calculate", {"expression": "(100 - 80) / 80 * 100"})
    assert good.ok is True
    assert good.content == "(100 - 80) / 80 * 100 = 25"


# ------------------------------------------------------------------- 注册表


def test_parameters_schema_is_derived_from_signature() -> None:
    """schema 从签名推导，可选参数写 `default` 且不进 `required`。"""

    async def demo(query: str, top_k: int = 5, mode: str | None = None) -> ToolResult:
        return ToolResult()

    schema = build_parameters_schema(demo)
    assert schema["type"] == "object"
    assert schema["required"] == ["query"]
    assert schema["properties"]["query"] == {"type": "string"}
    assert schema["properties"]["top_k"] == {"type": "integer", "default": 5}
    # `str | None` 必须带 null，否则模型不会传 null 而会硬编一个空字符串。
    assert schema["properties"]["mode"]["type"] == ["string", "null"]


def test_registry_rejects_duplicate_name() -> None:
    """重名必须报错：静默覆盖会让模型看到一份 schema、执行另一个函数。"""
    registry = ToolRegistry()

    async def handler() -> ToolResult:
        return ToolResult()

    spec = ToolSpec(
        name="dup", description="", parameters={"type": "object"}, kind="read", handler=handler
    )
    registry.register(spec)
    with pytest.raises(ValueError, match="工具名重复"):
        registry.register(spec)


async def test_invoke_unknown_tool_returns_result_not_raise() -> None:
    """未知工具名走 `ok=False`（照 OpenAI Swarm 的做法），绝不抛异常。"""
    registry = build_default_registry()
    result = await registry.invoke("no_such_tool", {})
    assert result.ok is False
    assert result.error is not None
    assert "no_such_tool" in result.error
    # 错误里要列出可用工具，模型才知道下一步该调哪个。
    assert "calculate" in result.error


async def test_invoke_repairs_malformed_json() -> None:
    """模型实测会发单引号 / 尾逗号 / 漏引号的键，json_repair 兜住它们。"""
    registry = build_default_registry()

    single_quoted = await registry.invoke("calculate", "{'expression': '(1+2)*3'}")
    assert single_quoted.ok is True
    assert single_quoted.content.endswith("= 9")


async def test_invoke_validates_arguments_before_calling_handler() -> None:
    """缺参数 / 多参数 / 类型错都要在 handler 之外挡掉，且文案能指导模型改。"""
    registry = build_default_registry()

    missing = await registry.invoke("calculate", {})
    assert missing.ok is False
    assert missing.error is not None and "缺少必需参数" in missing.error

    extra = await registry.invoke("calculate", {"expression": "1+1", "unit": "元"})
    assert extra.ok is False
    assert extra.error is not None and "不接受参数" in extra.error

    typed = ToolRegistry()

    @typed.tool(name="count", description="count things")
    async def count(n: int = 1) -> ToolResult:
        return ToolResult(content=str(n))

    wrong_type = await typed.invoke("count", {"n": "十条"})
    assert wrong_type.ok is False
    assert wrong_type.error is not None and "n" in wrong_type.error

    # int 收到 bool 不能当成 1 放过 —— 否则工具内部就会用 0/1 静默算错。
    bool_as_int = await typed.invoke("count", {"n": True})
    assert bool_as_int.ok is False


async def test_invoke_turns_handler_exception_into_result() -> None:
    """handler 内部炸了也只能变成 ToolResult —— 一个 ValueError 不该让整轮 500。"""
    registry = ToolRegistry()

    @registry.tool(name="boom", description="always raises")
    async def boom() -> ToolResult:
        raise RuntimeError("上游炸了")

    result = await registry.invoke("boom", {})
    assert result.ok is False
    assert result.error == "RuntimeError: 上游炸了"


# ------------------------------------------------------------------- 内置工具集


async def test_search_tools_are_optional_and_injected() -> None:
    """检索类工具只在注入实现时注册 —— 没数据库的环境不该出现「点了就 500」的工具。"""
    bare = build_default_registry()
    assert "search_knowledge" not in bare.names()
    assert "get_chunk_context" not in bare.names()

    async def fake_search(query: str, mode: str, top_k: int) -> ToolResult:
        return ToolResult(content=f"[{mode}/{top_k}] 关于 {query} 的片段", data={"hit": 1})

    async def fake_context(chunk_id: int, window: int) -> ToolResult:
        return ToolResult(content=f"chunk {chunk_id} ±{window}", data={"chunk_id": chunk_id})

    injected = build_default_registry(search_knowledge=fake_search, get_chunk_context=fake_context)
    assert "search_knowledge" in injected.names()

    hit = await injected.invoke("search_knowledge", {"query": "切片策略", "top_k": 3})
    assert hit.ok is True
    assert hit.content == "[hybrid/3] 关于 切片策略 的片段"

    context = await injected.invoke("get_chunk_context", {"chunk_id": 42, "window": "1"})
    assert context.ok is False
    assert context.error is not None and "window" in context.error

    # int 可以当 float 用（JSON 里 5 和 5.0 都是合法 number）；这里顺带验证
    # 省略可选参数时走 apply_defaults 得到 window=1。
    ok_context = await injected.invoke("get_chunk_context", {"chunk_id": 42})
    assert ok_context.ok is True
    assert ok_context.content == "chunk 42 ±1"


async def test_get_gateway_stats_without_dependencies() -> None:
    """没注入账本/熔断器时要给出可读的降级说明，不能抛 KeyError。"""
    registry = build_default_registry()
    result = await registry.invoke("get_gateway_stats", {})
    assert result.ok is True
    assert "不可用" in result.content


async def test_get_gateway_stats_reads_ledger_and_breaker() -> None:
    """注入后要真的读到累计值与熔断状态 —— 这是 D5「该调用」的样本。"""

    class FakeLedger:
        def snapshot(self, *, recent: int = 20) -> dict[str, object]:
            assert recent == 0  # 工具只要累计值，不要明细
            return {
                "requests": 7,
                "prompt_tokens": 1200,
                "completion_tokens": 300,
                "total_tokens": 1500,
                "cost_usd": 0.001234,
                "by_model": {"deepseek-flash": {}},
            }

    class FakeBreaker:
        def snapshot(self) -> dict[str, str]:
            return {"deepseek/deepseek-flash": "closed"}

    registry = build_default_registry(usage_ledger=FakeLedger(), circuit_breaker=FakeBreaker())
    result = await registry.invoke("get_gateway_stats", {})
    assert result.ok is True
    assert "7 次请求" in result.content
    assert "1500 token" in result.content
    assert "$0.001234" in result.content
    assert "deepseek/deepseek-flash=closed" in result.content


def test_dict_annotation_maps_to_an_object() -> None:
    """`dict` 以前会**静默**退化成 `{"type": "string"}` —— 模型照 schema 传字符串。

    症状很隐蔽：schema 说 string，模型就传 `"{'a': 1}"` 或者干脆 `"a=1"`，
    然后 handler 拿到一个 str 当成 dict 用。所以这个分支必须单独钉住。
    """

    async def demo(mapping: dict[str, int], loose: dict) -> ToolResult:
        return ToolResult()

    schema = build_parameters_schema(demo)
    assert schema["properties"]["mapping"] == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }
    assert schema["properties"]["loose"] == {"type": "object"}


def test_nested_dict_value_type_is_preserved() -> None:
    """值类型要递归进去：`dict[str, list[str]]` 的 additionalProperties 是数组。"""

    async def demo(tags: dict[str, list[str]]) -> ToolResult:
        return ToolResult()

    schema = build_parameters_schema(demo)
    assert schema["properties"]["tags"]["additionalProperties"] == {
        "type": "array",
        "items": {"type": "string"},
    }


def test_parameters_override_wins_over_the_signature() -> None:
    """嵌套太深的东西靠注解推不出来，得能手写整份 schema。

    `todos` 就是这种形状：`list[dict[str, str]]` 只能推出「字符串数组的对象」，
    推不出「每项必须有 content 和 status、status 只许三种值」。
    """
    registry = ToolRegistry()
    manual = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {"type": "string", "enum": ["pending", "in_progress"]},
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["todos"],
    }

    @registry.tool(name="hand_written", description="手写 schema", parameters=manual)
    async def hand_written(todos: list[dict[str, str]]) -> ToolResult:
        return ToolResult(content=str(len(todos)))

    spec = registry.get("hand_written")
    assert spec.parameters == manual
    # 覆盖是**整份替换**，不与推导结果合并 —— 半合并的语义没法让调用方预测。
    assert "todos" in spec.parameters["properties"]
    assert spec.to_openai_tool()["function"]["parameters"] == manual


def test_without_an_override_the_signature_still_wins() -> None:
    """没传 `parameters` 时行为不变，别把默认路径改坏。"""

    async def demo(query: str, top_k: int = 5) -> ToolResult:
        return ToolResult()

    registry = ToolRegistry()
    registry.tool(name="derived", description="")(demo)
    spec = registry.get("derived")
    assert spec.parameters["required"] == ["query"]
    assert spec.parameters["properties"]["top_k"] == {"type": "integer", "default": 5}


# ------------------------------------------------------------------ 结果上限


def _dump_registry(size: int, *, result_max_chars: int | None = None) -> ToolRegistry:
    registry = ToolRegistry()

    @registry.tool(name="dump", description="dump", result_max_chars=result_max_chars)
    async def dump() -> ToolResult:
        return ToolResult(content="x" * size)

    return registry


async def test_oversized_result_is_truncated_and_reports_the_original_size() -> None:
    """读大文件 / 跑命令的输出没有上界；不截断就会把几十万字符塞进下一轮 prompt。"""
    size = MAX_TOOL_RESULT_CHARS * 2
    registry = _dump_registry(size)

    result = await registry.invoke("dump", {})

    assert result.ok is True
    assert result.content.startswith("x" * MAX_TOOL_RESULT_CHARS)
    # 截断说明里必须有原始长度：模型要靠它决定换更窄的查询，而不是盲目重试。
    assert f"原始 {size} 字符，只保留前 {MAX_TOOL_RESULT_CHARS} 字符" in result.content
    assert result.data == {"truncated_chars": size}


async def test_result_within_the_limit_is_passed_through() -> None:
    registry = _dump_registry(10)

    result = await registry.invoke("dump", {})

    assert result.content == "x" * 10
    assert result.data is None


async def test_per_tool_limit_overrides_the_default() -> None:
    registry = _dump_registry(500, result_max_chars=100)

    result = await registry.invoke("dump", {})

    assert result.content.startswith("x" * 100)
    assert "原始 500 字符" in result.content
