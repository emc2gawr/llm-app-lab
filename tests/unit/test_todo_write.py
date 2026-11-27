"""B2：`todo_write` 工具、它的清单校验，以及清单怎么走到界面。

分三组，每组对着一个「错了会静默出错」的地方：

1. **校验**（`parse_todos`）：模型给的 JSON 不合法时，报错文案必须能让它下一轮
   自己改对。写成"参数错误"它只会原样重试，然后被护栏按重复调用拦下 —— 用户
   看到的是"模型卡住了"，而不是"它的清单写错了"。
2. **装配**（注册表）：`todo_write` 不依赖工作目录，所以没有 `file_root` 时也
   必须在。它也不该要审批 —— 待办是纯内存的推理脚手架，碰不到任何东西。
3. **串起来**（`run_agent`）：`ToolResult.data` 要真的出现在 `ToolExecuted` 上。
   这一条最容易漏：`data` 字段在 `tools.py` 里存在了很久，但在 B2 之前**没有
   任何一处读过它** —— 少接一根线，界面上的待办面板永远是空的，而所有后端测试
   仍然全绿。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from lab.agent import todo
from lab.agent.loop import AgentEvent, ToolExecuted, run_agent
from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider

# ------------------------------------------------------------------ 清单校验


def test_parse_accepts_the_documented_shape() -> None:
    parsed = todo.parse_todos(
        [
            {"content": "读一遍现有实现", "status": "completed"},
            {"content": "写工具", "status": "in_progress"},
        ]
    )
    assert [item.content for item in parsed] == ["读一遍现有实现", "写工具"]
    assert [item.status for item in parsed] == ["completed", "in_progress"]


def test_parse_trims_content() -> None:
    """两侧空白要削掉。

    不削的后果不是难看：去重是拿 `content` 比的，`"写工具"` 与 `" 写工具 "`
    会被当成两条，界面上出现两行看着一模一样的东西。
    """
    parsed = todo.parse_todos([{"content": "  写工具  ", "status": "pending"}])
    assert parsed[0].content == "写工具"


def test_parse_keeps_order() -> None:
    """顺序是模型想表达的执行顺序，不能按状态重排。

    面板上显示的是这份顺序（不是按状态分组）：用户扫一眼就知道"下一步是哪个"，
    重排成"先做完的、再没做的"反而看不出接下来该干什么。
    """
    parsed = todo.parse_todos(
        [
            {"content": "第三件", "status": "pending"},
            {"content": "第一件", "status": "completed"},
            {"content": "第二件", "status": "in_progress"},
        ]
    )
    assert [item.content for item in parsed] == ["第三件", "第一件", "第二件"]


def test_parse_accepts_empty_list_as_clear() -> None:
    """空数组是合法输入 = 清空清单，不是错误。

    模型干完活之后会说"清单已清空"；如果这里报错，它会以为清空失败，
    于是把一份已经做完的清单又发一遍。
    """
    assert todo.parse_todos([]) == []


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({"content": "a", "status": "pending"}, "必须是数组"),
        ("[]", "必须是数组"),
        (None, "必须是数组"),
    ],
)
def test_parse_rejects_non_list(raw: Any, expected: str) -> None:
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos(raw)
    assert expected in str(excinfo.value)


def test_parse_rejects_too_many_items() -> None:
    """上限 20 项。报错要说"只列接下来要做的几步"，否则模型会把 21 项删成 20 项。"""
    raw = [
        {"content": f"第 {index} 件", "status": "pending"} for index in range(todo.MAX_TODOS + 1)
    ]
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos(raw)
    message = str(excinfo.value)
    assert f"最多 {todo.MAX_TODOS} 项" in message
    assert "只列接下来要做的几步" in message


def test_parse_allows_exactly_the_limit() -> None:
    raw = [{"content": f"第 {index} 件", "status": "pending"} for index in range(todo.MAX_TODOS)]
    assert len(todo.parse_todos(raw)) == todo.MAX_TODOS


def test_parse_rejects_non_object_item() -> None:
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos(["写工具"])
    assert "第 1 项必须是对象" in str(excinfo.value)


def test_parse_rejects_extra_fields() -> None:
    """多余字段直接拒，不忽略。

    忽略的话会出现"模型以为它写了 `priority`，界面上却没有"——反正两边都没错，
    但下次它会继续写，而这个字段永远不会生效。schema 里也写了
    `additionalProperties: false`，两处必须一致。
    """
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos([{"content": "写工具", "status": "pending", "priority": 1}])
    message = str(excinfo.value)
    assert "多余字段" in message
    assert "priority" in message


@pytest.mark.parametrize("content", ["", "   ", 123, None])
def test_parse_rejects_blank_content(content: Any) -> None:
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos([{"content": content, "status": "pending"}])
    assert "content" in str(excinfo.value)


def test_parse_rejects_overlong_content() -> None:
    """上限 200 字，报错要带上实际字数和"写成一句话"。"""
    long_text = "长" * (todo.MAX_TODO_CONTENT_CHARS + 1)
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos([{"content": long_text, "status": "pending"}])
    message = str(excinfo.value)
    assert f"{todo.MAX_TODO_CONTENT_CHARS + 1} 字" in message
    assert "写成一句话" in message


def test_parse_rejects_duplicate_content() -> None:
    """重复条目要拒。

    不拒的后果是界面上的 `key` 撞车（条目没有 id，用 `content` 当 key），
    React 会丢掉其中一行，而清单里的计数还是 2 —— 用户数不出来哪里不对。
    """
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos(
            [
                {"content": "写工具", "status": "pending"},
                {"content": "写工具", "status": "completed"},
            ]
        )
    message = str(excinfo.value)
    assert "第 2 项与前面的条目重复" in message
    assert "写工具" in message


def test_parse_rejects_unknown_status() -> None:
    with pytest.raises(todo.TodoError) as excinfo:
        todo.parse_todos([{"content": "写工具", "status": "done"}])
    message = str(excinfo.value)
    assert "'done'" in message
    assert "pending / in_progress / completed" in message


def test_error_is_value_error_not_app_error() -> None:
    """`TodoError` 必须是 `ValueError` 的子类，**且不能是 `AppError`**。

    前者：`ToolRegistry` 与上层都按 `ValueError` 兜底。
    后者：`AppError` 会被 API 层翻成 HTTP 状态码，而这条错误是**给模型看的**，
    不是给调用方的 —— 它必须原样进 `ToolResult.error`，让模型下一轮改对。
    """
    assert issubclass(todo.TodoError, ValueError)
    assert not any(base.__name__ == "AppError" for base in todo.TodoError.__mro__)


# ------------------------------------------------------------------ 渲染


def test_counts_keeps_zero_keys() -> None:
    """三个键恒在，哪怕是 0。

    前端按 `counts[status]` 取数，缺键会变成 `undefined`，`undefined > 0` 是
    false —— 显示上碰巧一样，但"少一个键"和"计数为 0"在日志里分不清。
    """
    parsed = todo.parse_todos([{"content": "写工具", "status": "in_progress"}])
    assert todo.counts(parsed) == {"pending": 0, "in_progress": 1, "completed": 0}


def test_render_says_cleared_for_empty_list() -> None:
    assert todo.render([]) == "待办清单已清空。"


def test_render_lists_every_item_with_its_status() -> None:
    parsed = todo.parse_todos(
        [
            {"content": "读实现", "status": "completed"},
            {"content": "写工具", "status": "in_progress"},
            {"content": "跑门禁", "status": "pending"},
        ]
    )
    text = todo.render(parsed)
    assert text.startswith("待办清单（共 3 项：")
    # 摘要里按「进行中 → 待办」报，因为那是"还剩什么"，做完的是背景。
    assert "1 项进行中" in text
    assert "1 项待办" in text
    assert "1. [已完成] 读实现" in text
    assert "2. [进行中] 写工具" in text
    assert "3. [待办] 跑门禁" in text


def test_as_payload_round_trips() -> None:
    """`as_payload` 的输出必须能被 `parse_todos` 原样吃回去。

    它进的是 `ToolResult.data`，前端拿到之后再落进 `meta`；某个版本改了渲染
    却没改解析，刷新一次就会报错 —— 这条断言把两头钉在一起。
    """
    raw = [
        {"content": "读实现", "status": "completed"},
        {"content": "写工具", "status": "in_progress"},
    ]
    payload = todo.as_payload(todo.parse_todos(raw))
    assert payload == raw
    assert todo.as_payload(todo.parse_todos(payload)) == payload


# ------------------------------------------------------------------ 装配


def _registry() -> ToolRegistry:
    return build_default_registry()


def test_todo_write_needs_no_working_directory() -> None:
    """没配工作目录也要在 —— 它不碰文件系统。

    这条断言防的是一个很自然的错误：把 `todo_write` 顺手写进
    `if file_root is not None:` 那一段里。症状是"只有开了任务模式 + 选了目录
    才有待办"，而它本该在任何会话里都可用。
    """
    assert "todo_write" in _registry().names()


def test_todo_write_is_read_kind_and_needs_no_approval() -> None:
    """只读、不审批。

    写成 `write` 会让每一次更新待办都弹一张审批卡 —— 用户在做一个多步任务时
    会被自己的进度更新打断十几次，最后他学会的是"关掉工具模式"。
    """
    registry = _registry()
    assert registry.kinds()["todo_write"] == "read"
    assert registry.needs_approval("todo_write") is False


def test_todo_write_uses_the_handwritten_schema() -> None:
    """schema 是手写的，不是从注解推的。

    注解只能推出"数组"，推不出 `items` 的形状 —— 而 `items` 才是模型真正
    需要看的（它得知道每项要 `content` 和 `status`、status 只有三个取值）。
    这条断言钉住 `parameters=` 覆盖入口真的生效。
    """
    registry = _registry()
    spec = next(item for item in registry.specs() if item["function"]["name"] == "todo_write")
    params = spec["function"]["parameters"]
    assert params["required"] == ["todos"]
    assert params["additionalProperties"] is False
    item = params["properties"]["todos"]["items"]
    assert item["additionalProperties"] is False
    assert item["required"] == ["content", "status"]
    assert item["properties"]["status"]["enum"] == ["pending", "in_progress", "completed"]
    assert params["properties"]["todos"]["maxItems"] == todo.MAX_TODOS


def test_todo_write_description_teaches_the_replace_semantics() -> None:
    """描述里必须讲清「整份替换」。

    不写的话模型会只发变化的那几项（它以为这是增量更新），于是清单越写越短，
    用户看到的是"已经做完的项消失了"。
    """
    registry = _registry()
    spec = next(item for item in registry.specs() if item["function"]["name"] == "todo_write")
    description = spec["function"]["description"]
    assert "整份" in description
    assert "替换" in description


# ------------------------------------------------------------------ 端到端（注册表）


def _invoke(registry: ToolRegistry, arguments: dict[str, Any]) -> ToolResult:
    return asyncio.run(registry.invoke("todo_write", arguments))


def test_invoke_returns_rendered_list_and_payload() -> None:
    result = _invoke(
        _registry(),
        {"todos": [{"content": "写工具", "status": "in_progress"}]},
    )
    assert result.ok is True
    assert "待办清单（共 1 项" in result.content
    assert result.data == {
        "tool": "todo_write",
        "todos": [{"content": "写工具", "status": "in_progress"}],
        "counts": {"pending": 0, "in_progress": 1, "completed": 0},
    }


def test_invoke_bad_status_returns_error_not_exception() -> None:
    """校验失败是 `ok=False`，**不抛异常**。

    抛出去的后果：`ToolRegistry.invoke` 会把它接住并翻成一句泛化的
    「工具执行失败」—— 模型看不到"status 只能是那三个值"，下一轮还是错的。
    """
    result = _invoke(_registry(), {"todos": [{"content": "写工具", "status": "done"}]})
    assert result.ok is False
    assert result.error is not None
    assert "pending / in_progress / completed" in result.error
    assert result.content == ""


def test_invoke_tool_message_is_prefixed_on_failure() -> None:
    """回给模型的那条消息要有 `ToolError:` 前缀。

    这是 `ToolResult.to_tool_message()` 的既有约定；模型据此区分"工具结果"
    与"工具报错"，系统提示里也按这个前缀教它分因。
    """
    result = _invoke(_registry(), {"todos": [{"content": "", "status": "pending"}]})
    assert result.to_tool_message().startswith("ToolError: ")


def test_invoke_missing_argument_names_the_field() -> None:
    """漏参数走注册表的 `_bind_arguments`，报错要指出是哪个参数。"""
    result = _invoke(_registry(), {})
    assert result.ok is False
    assert "todos" in (result.error or "")


# ------------------------------------------------------------------ 串到循环里


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


async def _collect(client: LLMClient, registry: ToolRegistry) -> list[AgentEvent]:
    events: list[AgentEvent] = []
    async for event in run_agent(
        client=client,
        registry=registry,
        messages=[{"role": "user", "content": "把这件事拆成几步"}],
    ):
        events.append(event)
    return events


def _client(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


async def test_tool_executed_carries_the_todo_payload() -> None:
    """`ToolResult.data` 必须出现在 `ToolExecuted.data` 上。

    这一根线断了的表现：后端全绿、SSE 帧里也没有 `data`、前端面板永远是空的。
    整条链路上没有任何一处会报错，所以必须有这条断言。
    """
    provider = MockProvider(
        settings=_settings(),
        content="已拆成三步。",
        tool_call_rounds=[
            [
                ToolCall(
                    id="call_1",
                    name="todo_write",
                    arguments='{"todos":[{"content":"读实现","status":"in_progress"}]}',
                )
            ]
        ],
    )

    events = await _collect(_client(provider), build_default_registry())

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert len(executed) == 1
    assert executed[0].name == "todo_write"
    assert executed[0].ok is True
    assert executed[0].data is not None
    assert executed[0].data["todos"] == [{"content": "读实现", "status": "in_progress"}]
    assert executed[0].data["counts"]["in_progress"] == 1


async def test_tool_executed_data_passes_through_untouched() -> None:
    """工具自己给的 `data` 原样透传，不被循环改写。

    `calculate` 给的是 `{"expression": ..., "value": ...}`。这条断言是 B2 的
    另一半：光验 `todo_write` 的 payload 只证明了"新代码这条路通"，而 `data`
    字段对所有工具都生效 —— 顺手改坏一处（比如循环里重新构造 `ToolResult`）
    的症状是"待办面板好好的，别的工具的 data 全丢了"，很难联想到一起。
    """
    provider = MockProvider(
        settings=_settings(),
        content="等于 2。",
        tool_call_rounds=[
            [ToolCall(id="call_1", name="calculate", arguments='{"expression":"1+1"}')]
        ],
    )

    events = await _collect(_client(provider), build_default_registry())

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert len(executed) == 1
    assert executed[0].name == "calculate"
    assert executed[0].data == {"expression": "1+1", "value": 2.0}


async def test_system_prompt_mentions_todo_write() -> None:
    """系统提示里得有第 9 条，否则模型不知道有这个工具。

    工具有 schema 只是"它可以在候选里被选中"，而"什么时候该用"只能靠提示词。
    """
    from lab.agent.loop import DEFAULT_SYSTEM_PROMPT

    assert "todo_write" in DEFAULT_SYSTEM_PROMPT
    assert "两步以上" in DEFAULT_SYSTEM_PROMPT


def test_summary_prompt_keeps_unfinished_todos() -> None:
    """压缩摘要的第 6 条要交代"把没做完的待办抄下来"。

    漏了这条，长任务被压缩一次之后就"忘了自己要做什么"——而那句话正是它自己
    在开头写的。
    """
    from lab.agent.compaction import _SUMMARY_PROMPT

    assert "待办" in _SUMMARY_PROMPT
