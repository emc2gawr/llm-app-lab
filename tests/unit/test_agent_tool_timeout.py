"""W8-B1：工具自己的墙钟上限（`ToolSpec.timeout_s`）。

为什么这几条要单独测：**超时值写错的后果既不报错也不崩**。工具照常返回一个
`ok=False` 的结果，接口 200，日志一行 INFO —— 只有盯着秒表的人能发现。
所以这里钉的是三件很具体的事：

1. 工具声明了 `timeout_s` 就用它，不是用循环的默认值；
2. 工具没声明就用调用方传进来的默认值，不是硬编码的 30；
3. 超时报错文案里印的是**真正生效的那个数**。

还有一条不那么显然的：**模型瞎编工具名时不能崩**。`timeout_for` 是在
`invoke` 之前跑的，如果它对未知名字抛异常，那么 `invoke` 里那句
「没有名为 X 的工具。可用工具：…」就永远走不到 —— 而那句是模型自我纠错的
唯一线索。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import pytest

from lab.agent.loop import DEFAULT_TOOL_TIMEOUT_S, _invoke_with_timeout, _tool_timeout_result
from lab.agent.tools import ToolHandler, ToolRegistry, ToolResult


def _registry_with_sleep(*, delay_s: float, timeout_s: float | None = None) -> ToolRegistry:
    """注册一个睡 `delay_s` 秒的工具，可指定它自己的超时。

    用 `asyncio.sleep` 而不是 `time.sleep`：`wait_for` 只能取消 await 点，
    同步阻塞的 handler 会把整个事件循环冻住，测出来的「超时」是假的 ——
    什么都没被取消，只是量到了墙钟时间。
    """
    registry = ToolRegistry()

    async def slow() -> ToolResult:
        await asyncio.sleep(delay_s)
        return ToolResult(content="终于好了")

    decorate: Callable[[ToolHandler], ToolHandler] = registry.tool(
        name="slow", description="测试用", timeout_s=timeout_s
    )
    decorate(slow)
    return registry


# --------------------------------------------------------------- timeout_for


def test_tool_spec_timeout_wins_over_the_default() -> None:
    """工具声明了就是它说了算。"""
    registry = _registry_with_sleep(delay_s=0, timeout_s=90.0)
    assert registry.timeout_for("slow", DEFAULT_TOOL_TIMEOUT_S) == 90.0


def test_tool_without_timeout_falls_back_to_the_caller_default() -> None:
    """没声明时取调用方给的默认值 —— 不是硬编码的 30。

    这个区别有意义：`run_agent(tool_timeout_s=5)` 应该让所有没单独声明的工具
    都变成 5 秒。如果这里返回 `DEFAULT_TOOL_TIMEOUT_S`，用户传的参数就静默失效。
    """
    registry = _registry_with_sleep(delay_s=0)
    assert registry.timeout_for("slow", 5.0) == 5.0


def test_timeout_for_unknown_tool_returns_the_default_instead_of_raising() -> None:
    """未知工具名不抛异常 —— 否则 `invoke` 的「可用工具：…」永远走不到。

    模型编造工具名是**正常输入**（它没见过真实列表时会猜），`invoke()` 专门
    为这种情况返回一条带可用列表的 `ok=False`。如果这里抛 `ToolNotFoundError`，
    异常会在 `_invoke_with_timeout` 里往上冒，整轮请求 500 —— 用户看到的是
    「服务器错误」，而不是「模型调了个不存在的工具，我让它换一个」。
    """
    registry = ToolRegistry()
    assert registry.timeout_for("no_such_tool", 30.0) == 30.0


async def test_unknown_tool_still_reaches_the_readable_error() -> None:
    """把上面那条结论端到端钉住：未知工具走完 `_invoke_with_timeout` 拿到的
    是「没有名为 X 的工具」，不是异常。"""
    result = await _invoke_with_timeout(ToolRegistry(), "no_such_tool", "{}", 30.0)
    assert result.ok is False
    assert result.error is not None
    assert "没有名为" in result.error
    assert "no_such_tool" in result.error


# ------------------------------------------------------------------ 真的超时


async def test_tool_timeout_fires_at_the_tools_own_budget() -> None:
    """工具声明 0.05 秒、干 5 秒的活 → 必须在 0.05 秒左右放弃。

    断言用「明显小于 5 秒」而不是「等于 0.05 秒」：CI 机器会漂，精确等时长的
    测试是 flaky 的制造机。真正要证明的是「它没等满 5 秒」。
    """
    registry = _registry_with_sleep(delay_s=5.0, timeout_s=0.05)
    started = time.perf_counter()
    result = await _invoke_with_timeout(registry, "slow", "{}", DEFAULT_TOOL_TIMEOUT_S)
    elapsed = time.perf_counter() - started

    assert result.ok is False
    assert result.data == {"tool": "slow", "timeout": True}
    assert elapsed < 1.0, f"没在工具自己声明的 0.05 秒内放弃，实际等了 {elapsed:.2f} 秒"


async def test_tool_succeeds_when_it_finishes_inside_its_own_budget() -> None:
    """预算够用时要正常返回 —— 别把「有 timeout_s」变成「一定超时」。"""
    registry = _registry_with_sleep(delay_s=0.01, timeout_s=5.0)
    result = await _invoke_with_timeout(registry, "slow", "{}", DEFAULT_TOOL_TIMEOUT_S)
    assert result.ok is True
    assert result.content == "终于好了"


async def test_caller_default_applies_when_the_tool_declares_nothing() -> None:
    """调用方把默认值压到 0.05 秒，没声明超时的工具要跟着变。

    这条是给 `run_agent(tool_timeout_s=...)` 用的：它是**全局旋钮**，
    工具没单独声明时必须对它生效，否则那个参数就是个装饰。
    """
    registry = _registry_with_sleep(delay_s=5.0)
    started = time.perf_counter()
    result = await _invoke_with_timeout(registry, "slow", "{}", 0.05)
    elapsed = time.perf_counter() - started

    assert result.ok is False
    assert elapsed < 1.0


# ----------------------------------------------------------------- 报错文案


def test_timeout_message_reports_the_effective_budget() -> None:
    """文案里的秒数必须是生效的那个 —— 报错了会把人往错方向引。

    工具声明 0.5 秒、结果文案写「30 秒未返回」的话，看日志的人会去查
    「为什么 30 秒就超时了」，而真相是这个工具只给了半秒。
    """
    result = _tool_timeout_result("search_web", 0.5)
    assert result.error is not None
    assert "0.5 秒" in result.error
    assert "30" not in result.error


def test_sub_second_budget_never_renders_as_zero() -> None:
    """小于 1 秒必须带小数。写死 `:.0f` 会印成「0 秒未返回」。

    0.4 秒的预算印成「0 秒」时，用户第一反应是程序算错了，而不是
    「这个工具本来就只给了这么点时间」—— 报错文案的第一职责是让人看懂。
    """
    error = _tool_timeout_result("search_web", 0.4).error
    assert error is not None
    assert "0 秒" not in error
    assert "0.4 秒" in error


@pytest.mark.parametrize(("budget", "expected"), [(1.0, "1 秒"), (30.0, "30 秒"), (90.0, "90 秒")])
def test_whole_second_budgets_render_without_decimals(budget: float, expected: str) -> None:
    """整秒不加小数点 —— 「30.00 秒」读起来像机器翻译。"""
    error = _tool_timeout_result("t", budget).error
    assert error is not None
    assert expected in error


def test_timeout_result_marks_itself_in_data() -> None:
    """`data["timeout"]` 是给调用方程序化判断用的（前端要把它显示成「超时」而不是
    普通的工具失败）。断言它是 True，不是字符串或缺失。"""
    result = _tool_timeout_result("calculate", 30.0)
    assert result.data is not None
    assert result.data["timeout"] is True
    assert result.data["tool"] == "calculate"
