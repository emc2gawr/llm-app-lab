"""协作式截止时刻：`lab.agent.deadline`。

这个模块能测的东西不多，但每一条都是「不这么写就会静默失效」的那种：

- `passed()` 在没有期限时必须返回 `False`，否则所有没设期限的调用都会立刻停；
- 期限必须**跟着上下文走**。`asyncio.to_thread` 会把当前 context 复制进工作线程，
  这正是它能在共享线程池里生效的全部原因 —— 这条不测，机制坏了没人发现；
- 必须能嵌套并在退出时还原。`_invoke_with_timeout` 每调一次工具就 arm 一次，
  嵌套漏还原的表现是「上一个工具的期限把下一个工具提前掐死」。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from lab.agent import deadline


def test_no_deadline_means_never_passed() -> None:
    """没 arm 过就永远不算到点 —— 默认值是 `None`，不是 0。"""
    assert deadline.CALL_DEADLINE.get() is None
    assert deadline.passed() is False


def test_zero_seconds_is_already_passed() -> None:
    with deadline.arm(0.0):
        assert deadline.passed() is True


def test_a_long_deadline_is_not_passed() -> None:
    with deadline.arm(1000.0):
        assert deadline.passed() is False


def test_negative_seconds_is_clamped_to_zero() -> None:
    """预算算成负数（超时预算比余量还小）时不能变成「永不到点」。

    调用方算 `budget - _grace_for(budget)` 时确实会出现负数，所以这里必须夹住，
    否则那一次调用等于没有期限。
    """
    with deadline.arm(-5.0):
        assert deadline.passed() is True


def test_deadline_is_a_monotonic_instant() -> None:
    """存的是 `monotonic()` 的绝对时刻，不是相对秒数。"""
    before = time.monotonic()
    with deadline.arm(30.0) as _:
        armed = deadline.CALL_DEADLINE.get()
    assert armed is not None
    assert before + 29.0 < armed <= time.monotonic() + 30.0


def test_exit_restores_the_previous_value() -> None:
    with deadline.arm(1000.0):
        assert deadline.passed() is False
        with deadline.arm(0.0):
            assert deadline.passed() is True
        # 内层退出后必须回到外层那个还很远的期限。
        assert deadline.passed() is False
    assert deadline.CALL_DEADLINE.get() is None


def test_exit_restores_even_when_the_body_raises() -> None:
    """`arm` 是 contextmanager，异常路径也必须还原。

    失败还原的症状是「上一个工具超时了，之后所有工具一开始就说超时」——
    这种 bug 只在错误路径上出现，正常路径的测试全绿。
    """
    with pytest.raises(RuntimeError, match="boom"):
        with deadline.arm(0.0):
            raise RuntimeError("boom")
    assert deadline.CALL_DEADLINE.get() is None
    assert deadline.passed() is False


async def test_deadline_follows_the_context_into_a_thread() -> None:
    """`asyncio.to_thread` 复制 context，所以工作线程里读得到同一个期限。

    这是整个机制的前提：`search_content` 跑在 `to_thread` 里，它要能看见
    `_invoke_with_timeout` 设的期限。哪天上游把这个实现换成 `ThreadPoolExecutor`
    直接提交（不复制 context），这里就会挂 —— 那正是我们想被挂醒的时刻。
    """
    with deadline.arm(1000.0):
        assert await asyncio.to_thread(deadline.passed) is False
    with deadline.arm(0.0):
        assert await asyncio.to_thread(deadline.passed) is True


async def test_deadlines_do_not_leak_between_concurrent_tasks() -> None:
    """两个并发任务各自的期限互不干扰。

    `contextvars` 在 `create_task` 时复制，所以这里是两个独立的 context。
    如果用模块级全局变量实现，先到点的那个会把另一个也掐死。
    """

    async def probe(seconds: float) -> bool:
        with deadline.arm(seconds):
            await asyncio.sleep(0)
            return deadline.passed()

    expired, far = await asyncio.gather(probe(0.0), probe(1000.0))
    assert expired is True
    assert far is False
    assert deadline.CALL_DEADLINE.get() is None


def test_overwriting_an_armed_deadline_inside_the_same_scope() -> None:
    """顺序调用两次 `arm` 必须是「后一个生效、退出一次就回到默认」。

    不是嵌套的两层 `with`，是同一层里先后进入：`set` 拿到的是不同的 token，
    `reset` 必须能各自还回去。
    """
    outer = deadline.arm(0.0)
    inner = deadline.arm(1000.0)
    outer.__enter__()
    assert deadline.passed() is True
    inner.__enter__()
    assert deadline.passed() is False
    inner.__exit__(None, None, None)
    assert deadline.passed() is True
    outer.__exit__(None, None, None)
    assert deadline.CALL_DEADLINE.get() is None
