"""W7-M2：工具注册表与内置工具。

设计取向（面试要能讲清的三条）：

1. **工具描述是模型唯一的说明书**。模型看不到函数体，只能读 `name` +
   `description` + `parameters`。所以描述里必须写清"什么时候该用"和"什么时候
   不该用"，而不是复述函数做什么。D2 那组对比实验就是围绕这一点做的。
2. **工具永远不抛异常给循环**。参数校验失败、业务拒绝、内部报错一律变成
   `ToolResult(ok=False, error=...)`，由循环包成 `role="tool"` 的消息喂回模型，
   让模型自己纠错。一旦抛出去，整轮就变成 500，模型连"改一下参数再试"的机会
   都没有 —— 这是课程点名三坑里的第二个。
3. **写操作先只注册不执行**。`create_ticket` 固定返回拒绝态，既给了模型一个
   "看起来能做但不能做"的诱惑位，也给 D5 评测提供"不该调用"的正样本。

注册表用装饰器 + 自动生成 JSON Schema，参照 OpenAI Swarm 的
`function_to_json`（`swarm/util.py`）：手写 schema 迟早和函数签名漂移，
而从 `inspect.signature` 推出 schema 只需要一次，还顺手拿到参数名的单一来源。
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

ToolKind = Literal["read", "write", "dangerous"]
"""工具的危险等级。

`read` 只读；`write` 会改外部状态（本仓库目前全部拒绝执行）；`dangerous`
留给后续周（Shell / HTTP 任意请求 / 文件写入）。等级本身不参与执行决策，
但注册表会把它放进 `kinds()`，D5 评测要按等级统计调用分布。
"""


class ToolResult(BaseModel):
    """一次工具执行的结果。**永远不抛异常**，失败也是一种结果。"""

    ok: bool = True
    #: 给模型看的正文。成功时是工具产出的摘要文本，失败时留空。
    content: str = ""
    #: 失败原因（`ok=False` 时有值）。与 `content` 分开是为了让循环能区分
    #: "工具业务拒绝"与"执行出错"，两者对模型的话术不一样。
    error: str | None = None
    #: 结构化附加信息：不发给模型，只进 SSE 轨迹帧与落库 meta。
    data: dict[str, Any] | None = None
    #: 本次耗时（毫秒），由循环填充。
    duration_ms: float = 0.0

    def to_tool_message(self) -> str:
        """拼成 `role="tool"` 消息的 content。

        失败时统一加 `ToolError:` 前缀，让模型一眼看出这不是正常结果 ——
        smolagents 的 `agents.py` 也是同样的约定（`is_error` 分支），
        和主流实现保持一致，模型对它的反应更可预测。
        """
        if self.ok:
            return self.content
        return f"ToolError: {self.error or '工具执行失败'}"


ToolHandler = Callable[..., Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的完整定义。`parameters` 就是发给上游 `tools[0].function` 里那部分。

    `timeout_s` 是**这个工具自己的墙钟上限**，`None` 表示用循环的默认值
    （`loop.DEFAULT_TOOL_TIMEOUT_S = 30`）。

    为什么超时要挂在工具上、而不是只留一个全局值：工具之间的耗时差了两个数量级。
    `calculate` 是微秒级，而接进来的 MCP 工具要起子进程、连远端、等对方调度，
    30 秒经常不够；反过来把全局值调大到 3 分钟，`calculate` 卡住时用户要干等 3 分钟才发现。
    挂在 `ToolSpec` 上还顺带解决一个更隐蔽的问题：**调用方拿不到工具名拼错的可能** ——
    超时值由 `registry.get(name)` 取，名字拼错会先在那里报错，而不是静默用了一个默认值。
    """

    name: str
    description: str
    parameters: dict[str, Any]
    kind: ToolKind
    handler: ToolHandler
    timeout_s: float | None = None
    #: 执行前是否要问用户。三个写工具都是 True。
    #:
    #: 为什么挂在 spec 上而不是由 kind 推断：`kind` 表达的是「这个工具会不会改变
    #: 外部状态」，审批表达的是「这个具体动作要不要人点头」。两者今天恰好对齐，
    #: 但把政策写进字段而不是推断，才有办法在没有 UI 的场景（headless / 测试）
    #: 单独关掉某几个工具的问询而保留它们的 kind 语义。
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
#: 两个都要认，否则工具的可选参数会被当成 string 且丢掉"可空"语义。
_UNION_ORIGINS: tuple[Any, ...] = (Union, UnionType)


def _resolved_annotations(handler: ToolHandler) -> dict[str, Any]:
    """把函数注解解析成真实类型对象。

    **这一步不能省**：本仓库每个模块都写了 `from __future__ import annotations`
    （PEP 563），函数签名里存的是字符串 `'int'` 而不是 `int`。直接读
    `param.annotation` 拿到的是 `str`，`_JSON_TYPES.get('int')` 永远是 None ——
    结果是**所有参数的 schema 都静默退化成 `{"type": "string"}`，类型校验一行
    都没生效，而且不报任何错**。`get_type_hints` 会按模块全局命名空间求值。

    求值失败时退回原始注解（局部类、前向引用都可能失败）：宁可少校验，
    也不能因为一个工具定义怪就整个注册表起不来。
    """
    try:
        return get_type_hints(handler)
    except Exception:  # noqa: BLE001 —— 解析注解失败不该拖垮工具注册
        return {
            name: param.annotation for name, param in inspect.signature(handler).parameters.items()
        }


def _schema_for_annotation(annotation: Any) -> dict[str, Any]:
    """把 Python 类型注解翻成一个 JSON Schema 片段。

    覆盖这几个工具真正用到的形状：基础类型 / `X | None` / `Literal` /
    `list[X]` / `dict[str, X]`。故意不引入 pydantic 的 `model_json_schema()`：
    那要求每个工具都定义 BaseModel，为了几个工具引入同样多的模型类不划算，也没
    换来额外保障 —— 真正的参数校验在 `invoke()` 里用 `inspect.bind` + 显式类型
    检查做。

    **`dict` 以前会静默退化成 `{"type": "string"}`**，那是个真缺口：模型看到
    `"string"` 就把一个 JSON 对象当成字符串塞进来（或者反过来把字符串当对象），
    然后在 `_bind_arguments` 那里撞一个和 schema 无关的错。现在按
    `dict[str, X]` 推断 `additionalProperties`；`dict` 裸注解给
    `{"type": "object"}`（不编造它约束不了的形状）。

    嵌套结构仍然只能靠 `registry.tool(parameters=...)` 手写 —— 像 `todos` 那种
    由对象数组构成的参数，从注解推断只能猜，手写一份 JSON Schema 更准确，也
    更省事（DSH 的 `defineTool` 就是全手写的）。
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
        # 默认值写进 schema 的 `default`：模型很依赖这个提示，不写它经常自己
        # 硬编一个值出来，或者干脆把可选参数当必需参数不敢调用。
        if param.default is not inspect.Parameter.empty:
            property_schema["default"] = param.default
        else:
            required.append(name)
        properties[name] = property_schema

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


# ------------------------------------------------------------------- 注册表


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
        needs_approval: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        """装饰器形式注册。默认从函数签名自动生成 schema，`parameters=` 可整个覆盖。

        **为什么留一个覆盖入口**：注解能表达的是 Python 的类型，而 JSON Schema
        能表达的还有「这个对象的哪个字段必填」「这个字符串只能是这三个值之一」
        「不许有别的字段」。像 `todo_write` 的 `todos: [{content, status}]`，
        从 `list[dict[str, str]]` 推出来只能是一个没有约束的对象数组 —— 模型看到
        就会自由发挥字段名。手写一份 schema 比写递归推断更准确，也更短。

        覆盖时**不做合并**：给一份就是这一份。半合并的语义（比如"用我的 items，
        你的 required"）没法让调用方预测结果，而 schema 是给模型看的契约，
        它必须完全等于作者写下的东西。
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
        """这个工具的墙钟上限；没单独设、或工具根本不存在，都用 `default`。

        这里**故意不抛 `ToolNotFoundError`**，和 `get()` 的行为刻意不同：
        `invoke()` 对未知工具名是「返回一条 ok=False 的可读结果」而不是抛异常
        （模型会瞎编工具名，那是正常输入不是编程错误）。如果这里抛，那么
        「模型调了个不存在的工具」就会在超时取值那一步炸掉整个请求 —— 而
        `invoke()` 精心写的「没有名为 X 的工具。可用工具：…」永远走不到。
        未知名字的超时值是多少根本不重要，真正要发生的事在 `invoke()` 里。
        """
        spec = self._specs.get(name)
        if spec is None or spec.timeout_s is None:
            return default
        return spec.timeout_s

    def needs_approval(self, name: str) -> bool:
        """这个工具执行前要不要问用户。

        和 `timeout_for()` 同一套理由：**未知工具名返回 False 而不是抛异常**。
        模型瞎编工具名是正常输入，那条路径必须走到 `invoke()` 里
        「没有名为 X 的工具」的分支，不能在这里炸掉整个请求。
        未知工具不需要审批 —— 它根本不会被执行。
        """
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
        """执行一个工具。**这是唯一入口，任何失败都转成 ToolResult。**

        顺序是刻意的：先解析 JSON（可能坏），再校验参数（可能缺/多/类型错），
        最后才执行。三步的失败文案不同，因为模型纠错的方式不同 ——
        "JSON 不合法"要它重写格式，"缺参数"要它补字段。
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
            return await spec.handler(**bound)
        except Exception as exc:  # noqa: BLE001 —— 工具绝不能把异常抛回循环
            # 故意捕获所有异常：第三方库抛什么都可能（ValueError / KeyError /
            # 自定义异常），让其中一个变成整轮 500 是最糟的处理方式。
            return ToolResult(
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                data={"tool": name},
            )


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
        # 模型偶尔给 `{'city': '北京'}` 单引号、尾逗号、漏引号的键。
        # json_repair 是仓库既有依赖（pyproject.toml），W1 的 extract 也在用。
        from json_repair import loads as repair_loads

        try:
            parsed = repair_loads(text)
        except Exception as exc:  # noqa: BLE001
            return {}, f"参数不是合法 JSON，且无法修复：{exc}"

    if not isinstance(parsed, dict):
        return {}, f"参数必须是 JSON 对象，收到 {type(parsed).__name__}"
    return parsed, None


def _scalar_types(annotation: Any) -> tuple[set[type], bool]:
    """从注解里取出"允许的标量类型"和"是否允许 None"。

    `str | None` 这种可选参数也要校验：模型把设备号写成数字 `1` 而不是 `"GW-01"`
    是高频错误，放过它工具内部就要自己吞掉类型问题。
    """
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

    # 多余参数先挡掉：`bind` 报的是 "unexpected keyword argument"，但模型更需要
    # "你给了哪些、这里只认哪些"，所以自己拼一句话。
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
    # 目的不是完备，而是把"模型把数字写成字符串"这类高频错误挡在工具外面 ——
    # 否则每个工具内部都要写一遍 `int(x)` 兜底。
    hints = _resolved_annotations(spec.handler)
    for name, value in bound.arguments.items():
        scalars, allows_none = _scalar_types(hints.get(name, inspect.Parameter.empty))
        if not scalars:
            continue
        if value is None:
            if allows_none:
                continue
            return {}, f"工具 {spec.name} 的参数 {name} 不能为 null"
        # bool 是 int 的子类，但把 `true` 当 integer 收下会让 `limit: bool` 一路
        # 传下去变成 1/0，所以先单独判掉。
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


# --------------------------------------------------------------- 领域数据（mock）

#: 工单库：模块级常量，不落库。W7 只做工具层，接真库是 W8 的事。
_TICKETS: tuple[dict[str, Any], ...] = (
    {
        "ticket_id": "TK-1001",
        "title": "无法上传 PDF",
        "status": "open",
        "priority": "high",
        "assignee": "张伟",
        "created_at": "2026-10-28",
        "tags": ["上传", "解析"],
    },
    {
        "ticket_id": "TK-1002",
        "title": "检索结果为空",
        "status": "in_progress",
        "priority": "high",
        "assignee": "李娜",
        "created_at": "2026-11-02",
        "tags": ["检索", "索引"],
    },
    {
        "ticket_id": "TK-1003",
        "title": "希望支持批量导入",
        "status": "open",
        "priority": "low",
        "assignee": "王强",
        "created_at": "2026-11-05",
        "tags": ["功能请求"],
    },
    {
        "ticket_id": "TK-1004",
        "title": "回答里出现旧文档内容",
        "status": "closed",
        "priority": "medium",
        "assignee": "张伟",
        "created_at": "2026-10-15",
        "tags": ["索引", "缓存"],
    },
    {
        "ticket_id": "TK-1005",
        "title": "登录后仍提示令牌无效",
        "status": "open",
        "priority": "medium",
        "assignee": "李娜",
        "created_at": "2026-11-09",
        "tags": ["鉴权"],
    },
)

#: 设备状态：同样是 mock。`updated_at` 固定，让同一轮对话里两次调用结果一致。
_DEVICES: tuple[dict[str, Any], ...] = (
    {
        "device_id": "GW-01",
        "name": "网关 1 号",
        "status": "online",
        "cpu_pct": 32.5,
        "mem_pct": 61.2,
        "firmware": "2.4.1",
        "updated_at": "2026-11-11 09:30",
    },
    {
        "device_id": "GW-02",
        "name": "网关 2 号",
        "status": "degraded",
        "cpu_pct": 88.9,
        "mem_pct": 79.4,
        "firmware": "2.3.9",
        "updated_at": "2026-11-11 09:30",
    },
    {
        "device_id": "GW-03",
        "name": "网关 3 号",
        "status": "offline",
        "cpu_pct": 0.0,
        "mem_pct": 0.0,
        "firmware": "2.4.1",
        "updated_at": "2026-11-10 22:07",
    },
)


# ------------------------------------------------------------------ 安全计算器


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

#: 算式长度上限。真实评测里模型写过的算式最长 60 多字符，200 足够宽松，
#: 但能挡住"把整篇文章当算式传进来"这种把 CPU 打满的输入。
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
        # 变量名不复用上面那个 `fn`：mypy 按第一次赋值钉死类型，
        # 一元/二元操作数个数不同，复用会让这个分支报 "Too few arguments"。
        unary = _UNARY_OPS.get(type(node.op))
        if unary is None:
            raise CalculateError(f"不支持的一元运算符：{type(node.op).__name__}")
        return float(unary(_eval_node(node.operand)))

    raise CalculateError(
        f"算式里不允许出现 {type(node).__name__}；只支持数字与 + - * / // % ** 和括号"
    )


def evaluate_expression(expression: str) -> float:
    """安全求值一个算术表达式。

    为什么不用 `eval()`：任何"过滤关键字"的写法都能被绕过
    （`().__class__.__bases__[0].__subclasses__()` 这条路一个字母关键字都不需要）。
    正确做法是**不进入解释器的名字解析**：先 `ast.parse(mode="eval")`，
    再自己按白名单递归求值，不在白名单里的节点类型一律拒绝。

    `mode="eval"` 还顺带保证了语法上只能是一个表达式 —— `import os`、`x = 1`、
    多行语句在解析阶段就失败，不需要额外过滤。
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
    """数字转字符串：整数不带 `.0`，小数最多 6 位且去掉尾随零。

    为什么不直接 `round(value, 6)`：`round(2.675, 2)` 是 `2.67`（二进制浮点），
    所以在展示层截断就够了，计算结果本身保持双精度。
    """
    if value.is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


# ------------------------------------------------------------ 执行结果的呈现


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

    顺序是刻意的：**先退出码，再 stderr，最后 stdout**。模型（和人）判断「这次
    跑成没跑成」看的是退出码，而 `seed` 式的顺序会让它先读一堆正常输出、再被
    末尾的 traceback 拽回来。traceback 放在 stdout 前面也同理。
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


# ---------------------------------------------------------------- 工具集合构造


def build_default_registry(
    *,
    usage_ledger: Any = None,
    circuit_breaker: Any = None,
    search_knowledge: Callable[[str, str, int], Awaitable[ToolResult]] | None = None,
    get_chunk_context: Callable[[int, int], Awaitable[ToolResult]] | None = None,
    mcp_tools: Sequence[ToolSpec] | None = None,
    file_root: Path | None = None,
) -> ToolRegistry:
    """造一个带全部内置工具的注册表。

    六个依赖都是**注入**而不是在工具内部 import：`UsageLedger` / `CircuitBreaker`
    是 API 层 `Depends` 管理的实例，工具自己 import 会拿到另一个对象，账本对不上、
    熔断状态对不上；检索需要 `AsyncSession` + `Embedder`，更是只能由调用方提供。
    这样也顺带让工具层能在没有数据库、没有网络的单测里跑 —— 传假函数就行。

    `mcp_tools` 是**当次请求的工具快照**（B1-4）。为什么不在这里 import
    `lab.mcp.manager` 自己去拿：MCP 服务器是进程级的长连接，而注册表是每请求一份
    （见 `agent_routes` 里那句注释），注册表自己去连会变成"每问一句话重连一次
    npx"。所以快照由调用方传进来，这一层只负责登记。

    `file_root` 是用户在设置页选的工作目录（B2）。为 `None` 时**不注册**六个文件
    工具：没配工作目录的用户不该看到六个「请先设置工作目录」的失败工具 ——
    模型会不断去调它们、然后向用户解释一个它根本解决不了的问题。这和
    `search_knowledge` 为 None 时不注册检索工具是同一条规则。
    """
    registry = ToolRegistry()

    # ---------------------------------------------------------- 1. 安全计算器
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

    # ------------------------------------------------------------- 2. 工单查询
    @registry.tool(
        name="query_ticket_db",
        kind="read",
        description=(
            "查询内部工单库（演示用的样例库，共 5 条）。"
            "用户问到具体工单号、工单进度、谁在处理、有哪些未关闭的工单时用它。"
            "如果是问产品功能或技术概念而不是某张具体工单，不要用它。"
        ),
    )
    async def query_ticket_db(
        status: str | None = None,
        keyword: str | None = None,
        limit: int = 10,
    ) -> ToolResult:
        """按状态与关键字过滤工单；两个条件都不传就返回全部（最多 limit 条）。

        `keyword` 同时匹配工单号、标题与标签 —— 工具描述里写了「问到具体工单号
        时用它」，实现必须跟上：只匹配标题/标签时按单号查会稳定返回空结果，
        而 `ok` 仍是 True，模型会如实转达「查无此单」，用户拿到错误结论。
        """
        rows = list(_TICKETS)
        if status:
            normalized = status.strip().lower()
            rows = [row for row in rows if row["status"] == normalized]
        if keyword:
            needle = keyword.strip().lower()
            # 工单号也要匹配：用户和模型最自然的用法就是「查 TK-1002」。
            # 只匹配标题与标签时，按单号查会稳定返回「没有符合条件的工单」，
            # 而工具仍是 ok=True —— 模型会如实转达「查无此单」，整条链路
            # 没有任何地方报错，用户拿到的是错误结论。
            rows = [
                row
                for row in rows
                if needle in str(row["ticket_id"]).lower()
                or needle in str(row["title"]).lower()
                or any(needle in str(tag).lower() for tag in row["tags"])
            ]
        capped = max(1, min(limit, 20))
        shown = rows[:capped]
        if not shown:
            return ToolResult(content="没有符合条件的工单。", data={"count": 0, "rows": []})
        lines = [
            f"{row['ticket_id']} [{row['status']}/{row['priority']}] "
            f"{row['title']} — 负责人 {row['assignee']}，创建于 {row['created_at']}"
            for row in shown
        ]
        return ToolResult(
            content=f"共 {len(rows)} 条，这里列出 {len(shown)} 条：\n" + "\n".join(lines),
            data={"count": len(rows), "rows": shown},
        )

    # ------------------------------------------------------------- 3. 设备状态
    @registry.tool(
        name="get_device_status",
        kind="read",
        description=(
            "查询网关设备的当前状态（在线/降级/离线、CPU、内存、固件版本）。"
            "用户问某台设备现在怎么样、为什么告警、负载多高时用它。"
            "问历史趋势或未来预测时不要用它 —— 它只返回当前快照。"
        ),
    )
    async def get_device_status(device_id: str | None = None) -> ToolResult:
        """按设备号查状态；不传就返回所有设备。"""
        if device_id:
            needle = device_id.strip().upper()
            matched = [row for row in _DEVICES if str(row["device_id"]).upper() == needle]
            if not matched:
                available = "、".join(str(row["device_id"]) for row in _DEVICES)
                return ToolResult(
                    ok=False,
                    error=f"没有设备 {device_id!r}。已知设备：{available}",
                    data={"device_id": device_id},
                )
            rows = matched
        else:
            rows = list(_DEVICES)

        lines = [
            f"{row['device_id']}（{row['name']}）：{row['status']}，"
            f"CPU {row['cpu_pct']}%，内存 {row['mem_pct']}%，"
            f"固件 {row['firmware']}，更新于 {row['updated_at']}"
            for row in rows
        ]
        return ToolResult(content="\n".join(lines), data={"count": len(rows), "rows": rows})

    # ------------------------------------------------ 4. 知识库检索（注入实现）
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

            `query` 的写法直接决定命中率：这是 chunk 级检索，一次问两个事实时
            返回的 top_k 条会在两个事实之间分摊名额，经常两边都不全（实测问
            「2025Q1 与 2026Q1 核心 CPI 差多少」，Q1 的那个数字就没进结果，
            模型据此得出「库里没有」的错误结论）。所以描述里明确要求拆开问。
            """
            return await search_knowledge(query, mode, top_k)

    # ------------------------------------------------ 5. 相邻片段（注入实现）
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

    # ------------------------------------------------------- 6. 写操作（拒止）
    @registry.tool(
        name="create_ticket",
        kind="write",
        description=(
            "创建一个新工单。注意：当前版本没有开放写操作，调用它会被拒绝。"
            "如果用户要求建工单，应该如实告知需要人工在工单系统里操作，"
            "不要假装已经创建成功，也不要换参数反复重试。"
        ),
    )
    async def create_ticket(
        title: str,
        detail: str = "",
        priority: str = "medium",
    ) -> ToolResult:
        """写操作占位：固定拒绝。

        为什么"注册但不执行"而不是干脆不注册：① 不注册的话模型根本不知道有这
        回事，用户说"帮我建个工单"它就自由发挥、假装成功 —— 这是幻觉；
        ② D5 评测需要"该调用但被拒"的样本，有这个工具才测得出来。
        """
        return ToolResult(
            ok=False,
            error=(
                "写操作未开放：create_ticket 目前只注册、不执行。"
                "请告知用户到工单系统手动创建，不要重复调用本工具。"
            ),
            data={"title": title, "detail": detail, "priority": priority, "dry_run": True},
        )

    # ------------------------------------------------- 7. 网关统计（注入实现）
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

    # ------------------------------------------------------ 8. 待办清单（无状态）
    # 一个「只回显一条清单」的工具为什么值得注册：多步任务里模型最容易丢的是
    # 「还剩什么没做」—— 上下文一压，前面几轮列的计划就没了，它于是从头再来一遍。
    # 把清单写在一条工具结果里同时解决三件事：模型下一轮还看得见（它在历史里）、
    # SSE 帧能把它带回前端、落库的 `meta` 里也有一份（刷新页面之后面板还在）。
    #
    # 为什么不落独立表：清单是**这一轮**推理的中间产物，不是用户资产。整份替换
    # （last-write-wins）保证「模型以为的清单」和「界面显示的清单」不可能漂移 ——
    # 一旦允许增量增删，就得给每项编 id，然后要处理「模型编了个不存在的 id」。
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

        校验失败返回 `ok=False` 而不是抛异常：这几条错误（重复项、status 拼错、
        条目太多）都是模型**下一轮自己就能改对**的，用 ToolError 回给它比让整个
        请求失败有用得多 —— 它看得见「第 3 项重复了」，就会重写一份。

        `data` 里放的是校验后的数组而不是原始入参：前端要的是一份干净的清单，
        让它在浏览器里再筛一遍类型只会多一个可能不同步的实现。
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

    # ------------------------------------------------- 9. 文件工具（注入工作目录）
    # 六个工具的实现在 `lab.agent.file_tools`，这里只做「注册 + 把路径解析错误
    # 翻成 ToolResult」。为什么不把校验写在工具函数里：`resolve_in_root` 是所有
    # 文件工具共用的**唯一**一道门 —— 六个工具各写一遍的话，迟早有一处退化成
    # `startswith` 前缀比较（`../x` 和同前缀的兄弟目录都能绕过它）。
    #
    # `timeout_s` 按操作给不同预算（列表 10 秒 / 读 15 秒 / 搜 20 秒）：文件 IO 本身
    # 不设超时，但**遍历**在网络盘或大目录上真的会卡住；而卡住的表现是「服务没反应」，
    # 用户完全不会联想到是文件工具。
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

        # ------------------------------------------------ 8b. 写工具（要审批）
        # 三个写工具与上面三个读工具共用 `_file_root` 与同一套 `resolve_in_root`：
        # 沙箱边界只有一道，读写不走两个判断。写工具的 kind 是 "write"、
        # needs_approval 是 True —— 前者让 UI 知道这个动作会改变磁盘，
        # 后者让循环在真正执行前停下来问人。
        #
        # `write_file` 的 description 里必须写清 `mode` 的语义和 `expected_hash`
        # 从哪来：模型不会看源码，它只看这段文字。写成"覆盖文件"它就会直接覆盖。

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

        # ---------------------------------------------------- 10. 执行代码（要审批）
        # 这个工具让模型进入「写代码 → 跑 → 读报错 → 改 → 再跑」的闭环。没有它，
        # 模型只能盲写文件：写错了它不知道，用户拿到一个跑不起来的脚本才发现。
        #
        # 为什么 kind 是 `dangerous` 而不是 `write`：它会执行模型自己写的任意代码，
        # 这是本仓库里唯一一个「模型的输出直接变成宿主机的执行指令」的地方。
        # `dangerous` 这个等级从 W7 就留在 `ToolKind` 里，一直没人用，就是给它留的。
        #
        # 隔离交给 `lab.agent.sandbox`（bwrap 优先、Landlock 兜底），两层都不可用时
        # 它抛 `SandboxUnavailable` —— 这里转成 `ToolResult(ok=False)`，模型会看到
        # 「这台机器没法执行代码」，从而改用 write_file 继续干活而不是反复重试。
        #
        # 也必须 `.tolist()` 到线程里跑：`subprocess.run` 是阻塞的，直接在事件循环
        # 里调会把心跳和其他请求一起卡死。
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

    # ------------------------------------------------ 11. MCP 服务器带进来的工具
    # 名字在 manager 那边已经拼好 `mcp__{server}__{tool}` 前缀并去重过，这里只登记。
    # 仍然兜住 ValueError：这个参数是公开的，手写的 spec 可能撞名；而"一个工具撞名"
    # 不该让整轮对话 500 —— 模型少一个工具还能用别的，对话直接失败就什么都没有了。
    for mcp_spec in mcp_tools or ():
        try:
            registry.register(mcp_spec)
        except ValueError:
            logger.warning("跳过重名的 MCP 工具：%s", mcp_spec.name)

    return registry


__all__ = [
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
