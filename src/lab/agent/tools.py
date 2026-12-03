"""工具注册表与内置工具。
schema 从 inspect.signature 推导（手写会漂移）；工具永不抛异常给循环，失败也转成 ToolResult(ok=False)。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import math
import operator
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import UnionType
from typing import Any, Final, Literal, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel

from lab.agent import file_tools, sandbox, todo

logger = logging.getLogger(__name__)

#: 单次工具结果回喂给模型的字符上限。工具输出（读文件 / 检索 / 跑命令）没有天然上界，
#: 不截断就会把几十万字符塞进下一轮 prompt —— 压缩器再忠实也只能按轮整段丢掉。
MAX_TOOL_RESULT_CHARS: Final[int] = 32_000

ToolKind = Literal["read", "write", "dangerous"]
"""工具的危险等级。

`read` 只读；`write` 会改外部状态（本仓库目前全部拒绝执行）；`dangerous`
留给后续周（Shell / HTTP 任意请求 / 文件写入）。等级本身不参与执行决策，
但注册表会把它放进 `kinds()`，D5 评测要按等级统计调用分布。
"""


class ToolResult(BaseModel):
    """一次工具执行的结果。**永远不抛异常**，失败也是一种结果。"""

    ok: bool = True
    #: 给模型看的正文（成功时是工具产出的摘要，失败时留空）。
    content: str = ""
    #: 失败原因（`ok=False` 时有值）。与 `content` 分开，让循环能区分「工具业务拒绝」
    #: 与「执行出错」—— 两者对模型的话术不一样。
    error: str | None = None
    #: 结构化附加信息：不发给模型，只进 SSE 轨迹帧与落库 meta。
    data: dict[str, Any] | None = None
    #: 本次耗时（毫秒），由循环填充。
    duration_ms: float = 0.0

    def to_tool_message(self) -> str:
        """拼成 role=tool 消息的 content；失败时加 ToolError: 前缀，模型据此认出这不是正常结果。"""
        if self.ok:
            return self.content
        return f"ToolError: {self.error or '工具执行失败'}"


_TRUNCATION_NOTICE = "\n\n[结果过长已截断：原始 {total} 字符，只保留前 {kept} 字符]"


def _cap_result(result: ToolResult, limit: int) -> ToolResult:
    """按 `limit` 截断过长的结果，并在末尾写明原始长度（模型据此收窄下一次请求）。

    截断放在注册表这一层：MCP 工具与之后新增的工具自动生效，循环里不用再判一次。
    """
    total = len(result.content)
    if limit <= 0 or total <= limit:
        return result
    notice = _TRUNCATION_NOTICE.format(total=total, kept=limit)
    return result.model_copy(
        update={
            "content": result.content[:limit] + notice,
            "data": {**(result.data or {}), "truncated_chars": total},
        }
    )


ToolHandler = Callable[..., Awaitable[ToolResult]]

#: MCP 只读工具超过这个数就改走「检索 + 调用」两个入口，别把上百个 schema 塞进每一轮 prompt。
MCP_CATALOG_LIMIT_DEFAULT: Final[int] = 64
MCP_FIND_TOOLS: Final[str] = "mcp_find_tools"
MCP_CALL_TOOL: Final[str] = "mcp_call_tool"


def _mcp_catalog_specs(read_tools: Sequence[ToolSpec]) -> list[ToolSpec]:
    """把超量的只读 MCP 工具收成两个入口。

    审批工具（`needs_approval=True`）**不进来**：走目录调用等于用一个工具名绕过按工具名的审批策略。
    调用失败永远返回 `ToolResult`，和别的工具保持一致。
    """
    by_name = {spec.name: spec for spec in read_tools}

    async def find_tools(query: str, limit: int = 8) -> ToolResult:
        needle = query.strip().lower()
        matches = [
            spec
            for spec in read_tools
            if not needle or needle in spec.name.lower() or needle in spec.description.lower()
        ]
        picked = matches[: max(1, min(limit, 20))]
        payload = {
            "tools": [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                }
                for spec in picked
            ],
            "matched": len(matches),
            "total": len(read_tools),
        }
        return ToolResult(
            content=json.dumps(payload, ensure_ascii=False),
            data={"matched": len(matches), "total": len(read_tools)},
        )

    async def call_tool(tool: str, arguments: dict[str, Any] | None = None) -> ToolResult:
        spec = by_name.get(tool)
        if spec is None:
            return ToolResult(
                ok=False,
                error=f"工具目录里没有 {tool!r}；先用 {MCP_FIND_TOOLS} 查准确名字。",
                data={"tool": tool},
            )
        try:
            return await spec.handler(**(arguments or {}))
        except TypeError as exc:
            return ToolResult(ok=False, error=f"参数不匹配：{exc}", data={"tool": tool})
        except Exception as exc:  # 工具自身炸了也不该把整轮对话带走
            logger.warning("MCP 目录工具执行失败：%s", exc)
            return ToolResult(ok=False, error=f"{tool} 执行失败：{exc}", data={"tool": tool})

    find_spec = ToolSpec(
        name=MCP_FIND_TOOLS,
        description=(
            "MCP 工具太多时按关键词检索工具目录，返回名字、用途与参数 schema。"
            "先查 here 再调用，不要凭记忆拼工具名。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词，可用工具名或用途片段"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
        kind="read",
        handler=find_tools,
    )
    call_spec = ToolSpec(
        name=MCP_CALL_TOOL,
        description=(
            "按名字调用目录里的只读 MCP 工具（参数放在 arguments 对象里）。"
            f"不认识的工具先 {MCP_FIND_TOOLS}；写操作类工具不在这里，按原工具名直接调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": f"{MCP_FIND_TOOLS} 返回的工具名"},
                "arguments": {"type": "object", "description": "该工具的参数对象"},
            },
            "required": ["tool"],
        },
        kind="read",
        handler=call_tool,
    )
    return [find_spec, call_spec]


def _expand_mcp_specs(specs: Sequence[ToolSpec], limit: int) -> list[ToolSpec]:
    """没超额原样返回；超额时只收「不问审批」的那批，其余仍逐个暴露。"""
    if limit <= 0 or len(specs) <= limit:
        return list(specs)
    direct = [spec for spec in specs if spec.needs_approval]
    read_tools = [spec for spec in specs if not spec.needs_approval]
    if len(read_tools) <= limit:
        return list(specs)
    return [*direct, *_mcp_catalog_specs(read_tools)]


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的完整定义。parameters 就是发给上游 tools[0].function 里的那部分。
    timeout_s 是这个工具自己的墙钟上限（None 用循环默认值）—— 工具之间耗时差两个数量级。
    """

    name: str
    description: str
    parameters: dict[str, Any]
    kind: ToolKind
    handler: ToolHandler
    timeout_s: float | None = None
    #: 结果正文的上限（字符）；None 用 `MAX_TOOL_RESULT_CHARS`。
    result_max_chars: int | None = None
    #: 执行前是否要问用户。三个写工具都是 True。
    #:
    #: 挂在 spec 上而不是由 `kind` 推断：审批是「这个动作要不要人点头」的政策，
    #: 与 `kind` 的「会不会改变外部状态」不重合，分开才能在 headless / 测试里
    #: 单独关掉某些工具的问询而保留它们的 kind 语义。
    needs_approval: bool = False

    def to_openai_tool(self) -> dict[str, Any]:
        """转成 OpenAI `tools` 数组里的一项。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# ------------------------------------------------------------ JSON Schema 生成

_JSON_TYPES: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
}

#: `str | None` 在运行时是 `types.UnionType`，`Optional[str]` 是 `typing.Union`。
#: 两个都要认，否则可选参数会被当成 string 且丢掉「可空」语义。
_UNION_ORIGINS: tuple[Any, ...] = (Union, UnionType)


def _resolved_annotations(handler: ToolHandler) -> dict[str, Any]:
    """把函数注解解析成真实类型对象。
    不解析（from __future__ import annotations 下注解是字符串）会让所有参数 schema 退化成 string 且不报错。
    """
    try:
        return get_type_hints(handler)
    except Exception:  # noqa: BLE001 —— 解析注解失败不该拖垮工具注册
        return {
            name: param.annotation for name, param in inspect.signature(handler).parameters.items()
        }


def _schema_for_annotation(annotation: Any) -> dict[str, Any]:
    """把注解翻成 JSON Schema：基础类型 / X|None / Literal / list[X] / dict[str, X]。
    嵌套结构（todos）用 registry.tool(parameters=...) 手写更准；真正的校验在 invoke() 里做。
    """
    if annotation in _JSON_TYPES:
        return {"type": _JSON_TYPES[annotation]}

    origin = get_origin(annotation)

    # `str | None` / `Optional[str]` → {"type": ["string", "null"]}
    if origin in _UNION_ORIGINS:
        members = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(members) == 1:
            inner = _schema_for_annotation(members[0])
            if "type" in inner:
                inner["type"] = [inner["type"], "null"]
            return inner
        # 多成员联合（本仓库暂未用到）：退化成不限类型，别给模型错误约束。
        return {}

    # Literal["a", "b"] → {"type": "string", "enum": [...]}
    if origin is Literal:
        options = list(get_args(annotation))
        kinds = {type(option) for option in options}
        schema: dict[str, Any] = {"enum": options}
        if len(kinds) == 1:
            json_type = _JSON_TYPES.get(next(iter(kinds)))
            if json_type is not None:
                schema["type"] = json_type
        return schema

    # list[str] / Sequence[str] → {"type": "array", "items": {...}}
    if origin in (list, Sequence):
        args = get_args(annotation)
        return {
            "type": "array",
            "items": _schema_for_annotation(args[0]) if args else {"type": "string"},
        }

    # dict[str, X] → {"type": "object", "additionalProperties": {...}}
    if origin is dict:
        args = get_args(annotation)
        if len(args) == 2:
            return {"type": "object", "additionalProperties": _schema_for_annotation(args[1])}
        return {"type": "object"}

    # 裸 dict / Dict（未标注键值类型）：仍然只说"是个对象"，不编造内部形状。
    if annotation is dict:
        return {"type": "object"}

    return {"type": "string"}


def build_parameters_schema(handler: ToolHandler) -> dict[str, Any]:
    """从函数签名推导 `parameters`；可选参数写 `default` 并移出 `required`。"""
    signature = inspect.signature(handler)
    hints = _resolved_annotations(handler)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for name, param in signature.parameters.items():
        if name in ("self", "cls"):
            continue
        annotation = hints.get(name, param.annotation)
        property_schema = (
            _schema_for_annotation(annotation)
            if annotation is not inspect.Parameter.empty
            else {"type": "string"}
        )
        # 默认值写进 schema 的 `default`：模型很依赖这个提示，不写它经常自己硬编一个值。
        if param.default is not inspect.Parameter.empty:
            property_schema["default"] = param.default
        else:
            required.append(name)
        properties[name] = property_schema

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


class ToolNotFoundError(KeyError):
    """按名字找不到工具。注册表内部用，`invoke()` 会把它转成 ToolResult。"""


@dataclass
class ToolRegistry:
    """工具注册表：注册、导出发给上游的 schema、按名字异步执行。"""

    _specs: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        """登记一个工具。重名直接报错 —— 静默覆盖会让模型看到一份、执行另一份。"""
        if spec.name in self._specs:
            raise ValueError(f"工具名重复：{spec.name}")
        self._specs[spec.name] = spec

    def tool(
        self,
        *,
        name: str | None = None,
        description: str,
        kind: ToolKind = "read",
        timeout_s: float | None = None,
        result_max_chars: int | None = None,
        needs_approval: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        """装饰器形式注册。schema 默认由函数签名推导，parameters= 可整体覆盖。
        覆盖时不合并：schema 是给模型看的契约，必须完全等于作者写下的东西。
        """

        def decorator(handler: ToolHandler) -> ToolHandler:
            self.register(
                ToolSpec(
                    name=name or handler.__name__,
                    description=description,
                    parameters=parameters
                    if parameters is not None
                    else build_parameters_schema(handler),
                    kind=kind,
                    handler=handler,
                    timeout_s=timeout_s,
                    result_max_chars=result_max_chars,
                    needs_approval=needs_approval,
                )
            )
            return handler

        return decorator

    def get(self, name: str) -> ToolSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise ToolNotFoundError(name) from exc

    def timeout_for(self, name: str, default: float) -> float:
        """这个工具的墙钟上限；没单独设或工具不存在都用 default（此处不抛错，模型会瞎编工具名）。"""
        spec = self._specs.get(name)
        if spec is None or spec.timeout_s is None:
            return default
        return spec.timeout_s

    def needs_approval(self, name: str) -> bool:
        """执行前是否要问用户；未知工具名返回 False（它不会被执行，错误在 invoke() 里说）。"""
        spec = self._specs.get(name)
        return spec is not None and spec.needs_approval

    def names(self) -> list[str]:
        """已注册的工具名，按注册顺序（让 prompt 与日志稳定可复现）。"""
        return list(self._specs)

    def specs(self) -> list[dict[str, Any]]:
        """转成发给上游的 `tools` 数组。"""
        return [spec.to_openai_tool() for spec in self._specs.values()]

    def kinds(self) -> dict[str, ToolKind]:
        return {name: spec.kind for name, spec in self._specs.items()}

    async def invoke(self, name: str, arguments: str | dict[str, Any]) -> ToolResult:
        """执行一个工具。这是唯一入口，任何失败都转成 ToolResult。
        顺序刻意：先解析 JSON、再校验参数、最后执行 —— 三步的失败文案不同，模型纠错方式不同。
        """
        try:
            spec = self.get(name)
        except ToolNotFoundError:
            available = "、".join(self.names()) or "（无）"
            return ToolResult(
                ok=False,
                error=f"没有名为 {name!r} 的工具。可用工具：{available}",
                data={"tool": name},
            )

        parsed, parse_error = _parse_arguments(arguments)
        if parse_error is not None:
            return ToolResult(ok=False, error=parse_error, data={"tool": name})

        bound, bind_error = _bind_arguments(spec, parsed)
        if bind_error is not None:
            return ToolResult(ok=False, error=bind_error, data={"tool": name})

        try:
            result = await spec.handler(**bound)
        except Exception as exc:  # noqa: BLE001 —— 工具绝不能把异常抛回循环
            # 故意捕获所有异常：第三方库抛什么都可能，让其中一个变成整轮 500 是最糟的。
            return ToolResult(
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                data={"tool": name},
            )
        limit = (
            spec.result_max_chars if spec.result_max_chars is not None else MAX_TOOL_RESULT_CHARS
        )
        return _cap_result(result, limit)


def _parse_arguments(arguments: str | dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """把模型给的 arguments 变成 dict。坏 JSON 用 json_repair 兜底一次。"""
    if isinstance(arguments, dict):
        return arguments, None

    text = (arguments or "").strip()
    if not text:
        return {}, None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # 模型偶尔给单引号、尾逗号、漏引号的键；json_repair 是仓库既有依赖，W1 也在用。
        from json_repair import loads as repair_loads

        try:
            parsed = repair_loads(text)
        except Exception as exc:  # noqa: BLE001
            return {}, f"参数不是合法 JSON，且无法修复：{exc}"

    if not isinstance(parsed, dict):
        return {}, f"参数必须是 JSON 对象，收到 {type(parsed).__name__}"
    return parsed, None


def _scalar_types(annotation: Any) -> tuple[set[type], bool]:
    """从注解取「允许的标量类型」与「是否允许 None」；可选参数也要校验（1 vs 「GW-01」）。"""
    if annotation in _JSON_TYPES:
        return {annotation}, False

    origin = get_origin(annotation)
    if origin in _UNION_ORIGINS:
        members = get_args(annotation)
        return {member for member in members if member in _JSON_TYPES}, type(None) in members
    return set(), False


def _bind_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """用 `inspect.bind` 做真实的参数校验，返回可直接调用的 kwargs。"""
    signature = inspect.signature(spec.handler)
    allowed = [name for name in signature.parameters if name not in ("self", "cls")]

    # 多余参数先挡掉：`bind` 报的是 "unexpected keyword argument"，而模型更需要「你给了
    # 哪些、这里只认哪些」，所以自己拼一句话。
    extra = sorted(set(arguments) - set(allowed))
    if extra:
        return {}, f"工具 {spec.name} 不接受参数 {extra}；可用参数：{sorted(allowed)}"

    missing = [
        name
        for name in allowed
        if signature.parameters[name].default is inspect.Parameter.empty and name not in arguments
    ]
    if missing:
        return {}, f"工具 {spec.name} 缺少必需参数 {missing}"

    try:
        bound = signature.bind(**arguments)
    except TypeError as exc:
        return {}, f"工具 {spec.name} 参数不合法：{exc}"

    # 轻量类型检查：只看标量参数（含 `X | None`），不递归校验 list / dict 元素。
    # 目的不是完备，而是把「模型把数字写成字符串」这类高频错误挡在工具外面。
    hints = _resolved_annotations(spec.handler)
    for name, value in bound.arguments.items():
        scalars, allows_none = _scalar_types(hints.get(name, inspect.Parameter.empty))
        if not scalars:
            continue
        if value is None:
            if allows_none:
                continue
            return {}, f"工具 {spec.name} 的参数 {name} 不能为 null"
        # bool 是 int 的子类，但把 `true` 当 integer 收下会让 `limit: bool` 变成 1/0，先判掉。
        if isinstance(value, bool):
            if bool in scalars:
                continue
            return {}, f"工具 {spec.name} 的参数 {name} 不接受布尔值"
        # int 可以当 float 用（JSON 里 5 和 5.0 都是合法的 number）。
        if isinstance(value, int) and float in scalars:
            continue
        if not any(isinstance(value, scalar) for scalar in scalars):
            expected = "/".join(sorted(_JSON_TYPES[scalar] for scalar in scalars))
            return {}, (
                f"工具 {spec.name} 的参数 {name} 应该是 {expected}，收到 {type(value).__name__}"
            )

    bound.apply_defaults()
    return dict(bound.arguments), None


class CalculateError(ValueError):
    """算式不合法或结果越界。工具内部转成 `ToolResult(ok=False)`。"""


#: 允许的二元运算。**没有任何函数调用节点，也没有属性访问** ——
#: 这决定了 `__import__("os").system(...)`、`().__class__` 这类逃逸没有语法入口。
_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

#: 算式长度上限。挡住「把整篇文章当算式传进来」这种把 CPU 打满的输入。
_MAX_EXPRESSION_CHARS: Final[int] = 200

#: 幂运算上限。`2 ** 999999999` 是 3 字节输入换 GB 内存的攻击，
#: 而业务上的增长率计算（`1.02 ** 8`）远达不到这个量级。
_MAX_POW_EXPONENT: Final[int] = 100
_MAX_POW_BASE: Final[int] = 10_000


def _eval_node(node: ast.AST) -> float:
    """白名单递归求值：只认数字字面量、二元运算、一元正负。"""
    if isinstance(node, ast.Constant):
        value = node.value
        # `bool` 是 `int` 的子类，但 `True * 2` 在业务上毫无意义，直接拒掉。
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise CalculateError("算式里只能出现数字，不能有字符串、布尔值或 None")
        return float(value)

    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        fn = _BIN_OPS.get(op_type)
        if fn is None:
            raise CalculateError(f"不支持的运算符：{op_type.__name__}")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if op_type is ast.Pow and (abs(right) > _MAX_POW_EXPONENT or abs(left) > _MAX_POW_BASE):
            raise CalculateError(
                f"幂运算超出安全范围（底数 ≤ {_MAX_POW_BASE}，指数 ≤ {_MAX_POW_EXPONENT}）"
            )
        if op_type in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
            raise CalculateError("除数不能为 0")
        result = fn(left, right)
        if isinstance(result, complex):
            raise CalculateError("结果是复数，这里只支持实数运算")
        return float(result)

    if isinstance(node, ast.UnaryOp):
        # 变量名不复用上面那个 `fn`：mypy 按第一次赋值钉死类型，复用会让这个分支报
        # "Too few arguments"。
        unary = _UNARY_OPS.get(type(node.op))
        if unary is None:
            raise CalculateError(f"不支持的一元运算符：{type(node.op).__name__}")
        return float(unary(_eval_node(node.operand)))

    raise CalculateError(
        f"算式里不允许出现 {type(node).__name__}；只支持数字与 + - * / // % ** 和括号"
    )


def evaluate_expression(expression: str) -> float:
    """安全求值算术表达式：ast.parse(mode=eval) 后按白名单递归求值，绝不 eval()。
    任何「过滤关键字」的 eval 都能被绕过（().__class__.__bases__ 这条路一个关键字都不需要）。
    """
    text = (expression or "").strip()
    if not text:
        raise CalculateError("算式不能为空")
    if len(text) > _MAX_EXPRESSION_CHARS:
        raise CalculateError(f"算式太长（{len(text)} 字符，上限 {_MAX_EXPRESSION_CHARS}）")

    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise CalculateError(f"算式语法错误：{exc.msg}") from exc

    try:
        result = _eval_node(tree.body)
    except (OverflowError, ZeroDivisionError) as exc:
        raise CalculateError(f"计算失败：{exc}") from exc

    if not math.isfinite(result):
        raise CalculateError("结果不是有限数（可能溢出了）")
    return result


def format_number(value: float) -> str:
    """数字转字符串：整数不带 .0，小数最多 6 位并去掉尾随零。"""
    if value.is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _describe_failure(run: sandbox.SandboxRun) -> str:
    """给 `ToolResult.error` 用的一句话。要够短 —— 它会进 UI 的失败条。"""
    if run.timed_out:
        return f"执行超时（超过 {int(run.duration_ms)} ms），进程已被终止。"
    if run.exit_code is None:
        return "执行被打断，没有拿到退出码。"
    tail = run.stderr.strip().splitlines()
    last = tail[-1] if tail else ""
    return f"退出码 {run.exit_code}：{last}" if last else f"退出码 {run.exit_code}"


def _format_run(run: sandbox.SandboxRun) -> str:
    """把一次执行拼成模型能读懂的一段文本。
    顺序刻意：先退出码、再 stderr、最后 stdout —— 先读一堆正常输出是最差的顺序。
    """
    parts: list[str] = [f"退出码：{run.exit_code if run.exit_code is not None else '（已终止）'}"]
    if run.timed_out:
        parts.append("状态：超时，进程已被 kill。")
    if run.notes:
        parts.extend(f"说明：{note}" for note in run.notes)

    if run.stderr.strip():
        clipped, was_clipped = sandbox._clip_output(run.stderr)  # noqa: SLF001
        parts.append("stderr：" + ("（已截断，只留头尾）" if was_clipped else ""))
        parts.append(clipped.rstrip())
    if run.stdout.strip():
        clipped, was_clipped = sandbox._clip_output(run.stdout)  # noqa: SLF001
        parts.append("stdout：" + ("（已截断，只留头尾）" if was_clipped else ""))
        parts.append(clipped.rstrip())
    if not run.stderr.strip() and not run.stdout.strip():
        parts.append("（没有输出）")

    return "\n".join(parts)


def build_default_registry(
    *,
    usage_ledger: Any = None,
    circuit_breaker: Any = None,
    search_knowledge: Callable[[str, str, int], Awaitable[ToolResult]] | None = None,
    get_chunk_context: Callable[[int, int], Awaitable[ToolResult]] | None = None,
    mcp_tools: Sequence[ToolSpec] | None = None,
    mcp_catalog_limit: int = MCP_CATALOG_LIMIT_DEFAULT,
    file_root: Path | None = None,
) -> ToolRegistry:
    """造一个带全部内置工具的注册表。依赖全部注入：账本/熔断由 API 层 Depends 管，自己 import 会
    拿到另一个对象；file_root 为 None 时不注册文件与执行工具（否则模型只会不断调它们、再向你解释）。
    """
    registry = ToolRegistry()

    @registry.tool(
        name="calculate",
        kind="read",
        description=(
            "计算一个纯算术表达式，支持 + - * / // % ** 和括号。"
            "凡是要算差值、增长率、百分比、同比环比，必须先调用它再下结论，"
            "不要自己心算 —— 你算错的概率比你以为的高。"
            "输入只能是数字和运算符，不能有单位、文字或单元格引用。"
        ),
    )
    async def calculate(expression: str) -> ToolResult:
        try:
            value = evaluate_expression(expression)
        except CalculateError as exc:
            return ToolResult(ok=False, error=str(exc), data={"expression": expression})
        # 把原始算式也回给模型：它经常把 (a-b)/b*100 写成 a-b/b*100，
        # 看到工具回显的算式能自己发现括号问题。
        return ToolResult(
            content=f"{expression} = {format_number(value)}",
            data={"expression": expression, "value": value},
        )

    if search_knowledge is not None:

        @registry.tool(
            name="search_knowledge",
            kind="read",
            description=(
                "在已入库的文档里做混合检索（向量 + BM25 + 精排），返回相关片段。"
                "用户问文档里写过什么、某个概念怎么定义、某个流程怎么走时用它。"
                "也用于查文档里的具体数字与指标（如季度 CPI 同比、报告原文结论）。"
                "query 要贴近原文措辞、一次只问一个事实："
                "对比两个季度就分两次查，把两个季度塞进一个 query 会互相稀释命中。"
                "它是唯一的知识来源：不要凭记忆回答文档类问题。"
            ),
        )
        async def search_knowledge_tool(
            query: str,
            mode: str = "hybrid",
            top_k: int = 5,
        ) -> ToolResult:
            """混合检索。

            `query` 的写法直接决定命中率：这是 chunk 级检索，一次问两个事实时返回的 top_k
            会在两个事实之间分摊名额，经常两边都不全。所以描述里明确要求拆开问。
            """
            return await search_knowledge(query, mode, top_k)

    if get_chunk_context is not None:

        @registry.tool(
            name="get_chunk_context",
            kind="read",
            description=(
                "取出某个片段前后各 N 个相邻片段，用来补全被切断的上下文。"
                "只有在 search_knowledge 返回的片段明显被截断、"
                "或需要看上下文才能判断时，才对它返回的 chunk_id 调用。"
            ),
        )
        async def get_chunk_context_tool(chunk_id: int, window: int = 1) -> ToolResult:
            return await get_chunk_context(chunk_id, window)

    @registry.tool(
        name="get_gateway_stats",
        kind="read",
        description=(
            "读取本网关自己的运行统计：累计请求数、token 消耗、成本、"
            "各 provider 的熔断状态。"
            "用户问花了多少钱、调了多少次模型、上游现在健康吗时用它。"
        ),
    )
    async def get_gateway_stats() -> ToolResult:
        payload: dict[str, Any] = {}
        if usage_ledger is not None:
            snapshot = usage_ledger.snapshot(recent=0)
            payload["usage"] = {
                "requests": snapshot["requests"],
                "prompt_tokens": snapshot["prompt_tokens"],
                "completion_tokens": snapshot["completion_tokens"],
                "total_tokens": snapshot["total_tokens"],
                "cost_usd": snapshot["cost_usd"],
                "models": list(snapshot["by_model"]),
            }
        if circuit_breaker is not None:
            payload["circuit_breaker"] = circuit_breaker.snapshot()

        if not payload:
            return ToolResult(
                content="运行统计不可用（未注入账本与熔断器）。", data={"available": False}
            )

        parts: list[str] = []
        usage = payload.get("usage")
        if isinstance(usage, dict):
            parts.append(
                f"累计 {usage['requests']} 次请求，{usage['total_tokens']} token"
                f"（prompt {usage['prompt_tokens']} / completion {usage['completion_tokens']}），"
                f"成本 ${usage['cost_usd']:.6f}"
            )
            if usage["models"]:
                parts.append("涉及模型：" + "、".join(str(m) for m in usage["models"]))
        breaker = payload.get("circuit_breaker")
        if isinstance(breaker, dict):
            if breaker:
                parts.append(
                    "熔断状态：" + "、".join(f"{key}={state}" for key, state in breaker.items())
                )
            else:
                parts.append("熔断状态：所有部署正常（无记录）")
        return ToolResult(content="；".join(parts), data=payload)

    # 清单写在一条工具结果里同时解决三件事：模型下一轮还看得见（它在历史里）、
    # SSE 帧能把它带回前端、落库的 `meta` 里也有一份（刷新页面之后面板还在）。
    # 整份替换（last-write-wins）而不是落独立表：清单只是这一轮推理的中间产物，
    # 一旦允许增量增删就得给每项编 id，然后要处理「模型编了个不存在的 id」。
    @registry.tool(
        name="todo_write",
        kind="read",
        description=(
            "记录并更新当前任务的待办清单，用来规划多步骤的工作。"
            "开始一件需要两步以上才能做完的事之前，先把要做的每一步列出来；"
            "每完成一步立刻更新状态。只做一件事的小任务不用调用。"
            "传的是**整份清单**（不是增量），上一份会被完全替换。"
            "status 只能是 pending / in_progress / completed，"
            "同一时间最多一项 in_progress。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "description": "整份待办清单，替换掉之前那一份。",
                    "maxItems": todo.MAX_TODOS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "一句话说清这一项要做什么。",
                            },
                            "status": {
                                "type": "string",
                                "enum": list(todo.STATUS_LABEL),
                                "description": "pending 待办 / in_progress 进行中 / completed 已完成。",
                            },
                        },
                        "required": ["content", "status"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["todos"],
            "additionalProperties": False,
        },
    )
    async def todo_write(todos: list[dict[str, Any]]) -> ToolResult:
        """收下整份清单、校验、回一条给人看的摘要。
        校验失败返回 ok=False 而不是抛异常：重复项/status 拼错模型下一轮自己就能改对。
        """
        try:
            parsed = todo.parse_todos(todos)
        except todo.TodoError as exc:
            return ToolResult(ok=False, error=str(exc), data={"tool": "todo_write"})
        return ToolResult(
            content=todo.render(parsed),
            data={
                "tool": "todo_write",
                "todos": todo.as_payload(parsed),
                "counts": todo.counts(parsed),
            },
        )

    # 六个工具的实现都在 `lab.agent.file_tools`，这里只做「注册 + 把路径解析错误翻成
    # ToolResult」。`resolve_in_root` 是所有文件工具共用的**唯一**一道门：各写一遍迟早
    # 有一处退化成 `startswith` 前缀比较（`../x` 和同前缀的兄弟目录都能绕过它）。
    # `timeout_s` 按操作给不同预算：文件 IO 本身不设超时，但**遍历**在网络盘或大目录
    # 上真的会卡住，而卡住的表现是「服务没反应」，用户不会联想到是文件工具。
    if file_root is not None:
        _file_root = file_root

        @registry.tool(
            name="list_directory",
            kind="read",
            timeout_s=file_tools.LIST_TIMEOUT_S,
            description=(
                f"列出用户工作目录 {_file_root} 里的目录树，每行显示类型、大小和名字。"
                f"只能访问这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "参数 path 是相对工作目录的路径（默认当前目录），depth 是最多层数。"
                "不要用它来找某个已知文件 —— 那个用 search_files；"
                "也不要为了读一个文件先列目录，直接 read_file 就行。"
            ),
        )
        async def list_directory_tool(path: str = ".", depth: int = 1) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.list_directory, _file_root, path, depth
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"path": path})
            return ToolResult(content=outcome.content, data=outcome.data)

        @registry.tool(
            name="read_file",
            kind="read",
            timeout_s=file_tools.READ_TIMEOUT_S,
            description=(
                f"读取用户工作目录 {_file_root} 里的一个文本文件，返回带行号的内容。"
                f"只能访问这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "大文件用 offset/limit 分段读，正文末尾会告诉你还剩多少行。"
                "文件超过 1 MB 会直接拒绝：那种文件要用 search_files 定位后再读。"
            ),
        )
        async def read_file_tool(
            path: str,
            offset: int = 1,
            limit: int = file_tools.MAX_READ_LINES,
        ) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.read_file, _file_root, path, offset, limit
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"path": path})
            return ToolResult(content=outcome.content, data=outcome.data)

        @registry.tool(
            name="search_files",
            kind="read",
            timeout_s=file_tools.SEARCH_TIMEOUT_S,
            description=(
                f"按文件名模式（glob）在用户工作目录 {_file_root} 里找文件，"
                "返回匹配文件的相对路径列表。"
                f"只能搜索这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "pattern 支持通配符，例如 **/*.md 找所有 Markdown、report*.pdf 找报告。"
                "它只匹配**文件名**，不搜索文件内容 —— 想知道某个词出现在哪个文件哪一行，"
                "用 search_content。"
            ),
        )
        async def search_files_tool(
            pattern: str,
            path: str = ".",
            max_results: int = file_tools.DEFAULT_SEARCH_RESULTS,
        ) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.search_files, _file_root, pattern, path, max_results
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"pattern": pattern})
            return ToolResult(content=outcome.content, data=outcome.data)

        @registry.tool(
            name="search_content",
            kind="read",
            timeout_s=file_tools.GREP_TIMEOUT_S,
            description=(
                f"在用户工作目录 {_file_root} 里按内容搜文本文件，返回"
                "「文件路径 + 行号 + 那一行」的分组结果。"
                "**要查某个函数/类/配置项在哪儿出现、某个报错是从哪冒出来的，用这个** ——"
                "不要用 search_files（它只匹配文件名），也不要为了找一行去 read_file 翻整个文件。"
                f"只能搜这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "pattern 是**正则**：找字面文本时记得转义 . * + ? ( ) [ ] 这些字符。"
                "path 缩小搜索范围（先在子目录里找，比整个工作目录快得多），"
                "glob 按文件名再筛一层，例如 *.py。"
                "命中之后如果要看上下文，再用 read_file 读那个文件的附近几行。"
            ),
        )
        async def search_content_tool(
            pattern: str,
            path: str = ".",
            glob: str = "",
            max_results: int = file_tools.DEFAULT_GREP_RESULTS,
        ) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.search_content, _file_root, pattern, path, glob, max_results
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"pattern": pattern})
            return ToolResult(content=outcome.content, data=outcome.data)

        # 三个写工具与读工具共用 `_file_root` 和同一套 `resolve_in_root`：沙箱边界只有
        # 一道，读写不走两个判断。kind="write" + needs_approval=True：前者让 UI 知道会
        # 改磁盘，后者让循环在真正执行前停下来问人。`write_file` 的 description 必须写清
        # `mode` 的语义和 `expected_hash` 从哪来 —— 模型不看源码，写成"覆盖文件"它就覆盖。

        @registry.tool(
            name="write_file",
            kind="write",
            needs_approval=True,
            timeout_s=file_tools.WRITE_TIMEOUT_S,
            description=(
                f"在用户工作目录 {_file_root} 里写一个文件。"
                f"只能写这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "mode=create（默认）在文件已存在时失败，适合新建文件；"
                "mode=overwrite 用于整份替换，**必须**带上 expected_hash —— "
                "它来自你上一次 read_file 结果里的 sha256，用来确认这期间文件没被别人改过。"
                "只想改文件里的几行就不要用这个工具，用 edit_file，它更安全也更省。"
                "父目录必须已存在，不会自动创建。"
            ),
        )
        async def write_file_tool(
            path: str,
            content: str,
            mode: str = "create",
            expected_hash: str | None = None,
        ) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.write_file, _file_root, path, content, mode, expected_hash
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"path": path})
            return ToolResult(content=outcome.content, data=outcome.data)

        @registry.tool(
            name="edit_file",
            kind="write",
            needs_approval=True,
            timeout_s=file_tools.EDIT_TIMEOUT_S,
            description=(
                f"把用户工作目录 {_file_root} 里某个文件中的一段文本换成另一段。"
                f"只能改这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "old_string 必须是从文件里逐字复制的原文（包括缩进），默认要求它在文件里"
                "**只出现一次** —— 多处命中会被拒绝，这时多带几行上下文让它唯一。"
                "改多处同样的文本才设 replace_all=true。"
                "要新建文件用 write_file；要整份重写也用 write_file(mode=overwrite)。"
            ),
        )
        async def edit_file_tool(
            path: str,
            old_string: str,
            new_string: str,
            replace_all: bool = False,
        ) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(
                    file_tools.edit_file, _file_root, path, old_string, new_string, replace_all
                )
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"path": path})
            return ToolResult(content=outcome.content, data=outcome.data)

        @registry.tool(
            name="delete_file",
            kind="write",
            needs_approval=True,
            timeout_s=file_tools.DELETE_TIMEOUT_S,
            description=(
                f"删除用户工作目录 {_file_root} 里的一个文件。"
                f"只能删除这个工作目录内的文件；目录之外的路径会返回错误，不要尝试。"
                "它只删单个文件，**不删目录**（删目录会被拒绝）。"
                "删之前先确认路径：删掉之后这个工具没有任何撤销手段。"
                "不确定要不要删的时候，先用 read_file 看一眼内容。"
            ),
        )
        async def delete_file_tool(path: str) -> ToolResult:
            try:
                outcome = await asyncio.to_thread(file_tools.delete_file, _file_root, path)
            except file_tools.FileAccessError as exc:
                return ToolResult(ok=False, error=str(exc), data={"path": path})
            return ToolResult(content=outcome.content, data=outcome.data)

        # 这个工具让模型进入「写代码 → 跑 → 读报错 → 改 → 再跑」的闭环；没有它，模型只能
        # 盲写文件，写错了它不知道。kind 是 `dangerous` 而不是 `write`：这是本仓库里唯一
        # 一个「模型的输出直接变成宿主机执行指令」的地方。隔离交给 `lab.agent.sandbox`
        # （bwrap 优先、Landlock 兜底），两层都不可用时抛 `SandboxUnavailable`，这里转成
        # `ToolResult(ok=False)`，模型会改用 write_file 继续干活而不是反复重试。也必须
        # `to_thread` 到线程里跑：`subprocess.run` 阻塞，直接在事件循环里调会卡死整个进程。
        if sandbox.available_tier() is not None:

            @registry.tool(
                name="run_code",
                kind="dangerous",
                needs_approval=True,
                timeout_s=sandbox.MAX_TIMEOUT_S + 15,
                description=(
                    "在一个隔离沙箱里执行 Python / Bash / PowerShell 代码，把 stdout、"
                    "stderr 和退出码返回给你。**只在这个用户的工作目录里执行**，"
                    "写文件只有这个目录可写，网络默认关闭。"
                    "两种用法二选一：① code 传一段代码直接执行（python/bash 用 -c，"
                    "pwsh 用 -Command），适合试一行写法、验证报错；"
                    "② path 传工作目录里已有的脚本文件（workdir 里的相对路径），"
                    "适合跑用户自己写好的脚本，这时语言按扩展名推断，也可以显式传 language。"
                    "脚本报错时 stderr 里会有完整的 traceback 和行号，照它改；"
                    "改完可以再调一次 —— 但别用完全相同的参数重试，那不会有新结果。"
                    "workdir 里没有 python 之外的依赖：要装包请让用户自己装。"
                ),
            )
            async def run_code_tool(
                code: str = "",
                path: str = "",
                language: str = "",
                timeout_s: float = sandbox.DEFAULT_TIMEOUT_S,
                net: bool = False,
            ) -> ToolResult:
                if not code and not path:
                    return ToolResult(
                        ok=False,
                        error="code 和 path 至少要给一个：code 是直接执行的代码，path 是工作目录里的脚本。",
                        data={"tool": "run_code"},
                    )
                if code and path:
                    return ToolResult(
                        ok=False,
                        error="code 和 path 只能给一个，不要同时给。",
                        data={"tool": "run_code"},
                    )
                if timeout_s <= 0 or timeout_s > sandbox.MAX_TIMEOUT_S:
                    return ToolResult(
                        ok=False,
                        error=f"timeout_s 要在 0 到 {sandbox.MAX_TIMEOUT_S} 秒之间。",
                        data={"tool": "run_code"},
                    )
                try:
                    run = await asyncio.to_thread(
                        sandbox.run,
                        workspace=_file_root,
                        language=language,
                        code=code,
                        path=path,
                        timeout_s=timeout_s,
                        net=net,
                    )
                except sandbox.SandboxLanguageError as exc:
                    return ToolResult(ok=False, error=str(exc), data={"tool": "run_code"})
                except sandbox.SandboxUnavailable as exc:
                    return ToolResult(
                        ok=False,
                        error=str(exc),
                        data={"tool": "run_code", "sandbox": sandbox.available_tier()},
                    )

                return ToolResult(
                    ok=run.ok,
                    content=_format_run(run),
                    error=None if run.ok else _describe_failure(run),
                    data={
                        "tool": "run_code",
                        "sandbox": run.tier,
                        "exit_code": run.exit_code,
                        "timed_out": run.timed_out,
                        "duration_ms": round(run.duration_ms, 1),
                    },
                )

    # 名字在 manager 那边已经拼好 `mcp__{server}__{tool}` 前缀并去重过，这里只登记。
    # 兜住 ValueError：手写的 spec 可能撞名，而一个工具撞名不该让整轮对话 500 ——
    # 模型少一个工具还能用别的，对话直接失败就什么都没有了。
    # 超过 `mcp_catalog_limit` 时只读工具收成「检索 + 调用」两个入口（见 `_expand_mcp_specs`）。
    for mcp_spec in _expand_mcp_specs(mcp_tools or (), mcp_catalog_limit):
        try:
            registry.register(mcp_spec)
        except ValueError:
            logger.warning("跳过重名的 MCP 工具：%s", mcp_spec.name)

    # 网页工具依赖 SearXNG 地址：没配就不注册，模型不会看到用不了的入口。
    # 函数内导入：`lab.agent.web_tools` 反向依赖本模块的 ToolSpec/ToolResult。
    from lab.agent.web_tools import build_web_tool_specs
    from lab.core.config import get_settings

    web_settings = get_settings()
    if web_settings.web_search_configured:
        for web_spec in build_web_tool_specs(web_settings):
            registry.register(web_spec)

    return registry


__all__ = [
    "MCP_CALL_TOOL",
    "MCP_CATALOG_LIMIT_DEFAULT",
    "MCP_FIND_TOOLS",
    "CalculateError",
    "ToolKind",
    "ToolNotFoundError",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "build_default_registry",
    "build_parameters_schema",
    "evaluate_expression",
    "format_number",
    "sandbox",
]
