"""W8-B3：写工具的**失败路径**，以及审批链路上几个「不会发生在正常流程里」的分支。

这一批用例全是给现有代码兜底的，看起来像凑覆盖率 —— 但每一处都对应一个真实的
故障形态，而且都是**只有异常路径才走得到**的那种：

1. 原子写的 `OSError`：磁盘满、被占用、权限不足。不兜住的话抛的是 `OSError`，
   `ToolRegistry.invoke()` 会把它变成「工具执行出错」，模型看到的是一句废话；
   兜住之后模型看到的是「写 xx 失败：PermissionError: ...」，它会知道该换路径。
2. `delete_file` 的 unlink 失败：文件被别的进程打开（Windows 上很常见）。
3. `canonical_arguments` 的 `json.dumps` 失败：参数里带了不可序列化的对象
   （`Path`、`datetime`）。退化成 `str()` 至少还能比对重复调用。
4. `_ensure_system_prompt` 的两条早返回：显式关掉 system prompt、或调用方自己
   已经给了一条 —— 重复插入会让模型收到两条互相矛盾的指令。
5. `run_agent(max_steps=0)`：应该当场拒绝，而不是跑一轮然后停在半路。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lab.agent import file_tools, loop
from lab.agent.approval import ApprovalBroker
from lab.agent.loop import (
    DEFAULT_SYSTEM_PROMPT,
    _ensure_system_prompt,
    canonical_arguments,
    run_agent,
)
from lab.agent.tools import ToolRegistry

# ============================================================ 原子写失败


def test_atomic_write_reports_the_os_error_as_a_readable_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`os.replace` 失败时必须是 `FileAccessError`，不能是裸 `OSError`。

    裸 `OSError` 会被 `ToolRegistry.invoke()` 的兜底 catch 成
    「工具执行出错：OSError: ...」，模型拿不到「写哪个文件失败了」这个信息。
    """
    target = tmp_path / "a.txt"

    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(file_tools.os, "replace", boom)

    with pytest.raises(file_tools.FileAccessError) as excinfo:
        file_tools._atomic_write(target, b"x", "a.txt")

    message = str(excinfo.value)
    assert "a.txt" in message
    # 同上：文案带的是最具体的异常类名。`OSError(28)` 会被 Python 提升成
    # `OSError`（errno 28 在 Linux 上就是 ENOSPC 的基类），这里只断言文件名
    # 与「失败」两件事，不钉死类名 —— 各平台拿到的子类不同。
    assert "失败" in message


def test_atomic_write_leaves_no_tmp_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写失败后不能留下 `.a.txt.tmp` 残骸。

    留下的后果比失败本身严重：下一次写入会读到旧残骸，或者用户看到一堆隐藏文件
    却不知道怎么来的。`finally` 里的 unlink 就是为这个存在的。
    """

    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(file_tools.os, "replace", boom)
    target = tmp_path / "a.txt"

    with pytest.raises(file_tools.FileAccessError):
        file_tools._atomic_write(target, b"x", "a.txt")

    assert list(tmp_path.iterdir()) == []


# ============================================================ 删除失败


def test_delete_file_reports_unlink_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """unlink 失败（Windows 上文件被别的进程打开）要变成能读的错误。"""
    target = tmp_path / "locked.txt"
    target.write_text("x", encoding="utf-8")

    def boom(self: Path) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(Path, "unlink", boom)

    with pytest.raises(file_tools.FileAccessError) as excinfo:
        file_tools.delete_file(tmp_path, "locked.txt")

    message = str(excinfo.value)
    assert "locked.txt" in message
    # 文案里是具体的异常类名（`PermissionError`），不是笼统的 `OSError` ——
    # 模型看到「Permission denied」才知道该换路径，看到「OSError」什么也做不了。
    assert "PermissionError" in message
    assert "Permission denied" in message


# ============================================================ canonical_arguments 兜底


def test_canonical_arguments_falls_back_to_str_for_unserializable_values() -> None:
    """参数里出现 `Path` 这类不可 JSON 序列化的值时，退化成 `str()`。

    这个函数只用来判断「模型是不是又用同样的参数调了一次」，判准不需要完美，
    但不能抛异常 —— 抛出去就是整轮对话 500，而原因只是模型传了个路径对象。
    """
    arguments = {"path": Path("/tmp/a.txt")}

    with pytest.raises(TypeError):
        json.dumps(arguments)

    result = canonical_arguments(arguments)

    assert "a.txt" in result
    assert result.startswith("{") or result.startswith("{")


def test_canonical_arguments_is_stable_for_the_same_input() -> None:
    """同样参数必须得到同样字符串 —— 否则「重复调用」永远检测不出来。"""
    first = canonical_arguments({"b": 2, "a": 1})
    second = canonical_arguments({"a": 1, "b": 2})

    assert first == second


# ============================================================ system prompt 早返回


def test_ensure_system_prompt_returns_history_untouched_when_disabled() -> None:
    """`system_prompt=None` 表示调用方明确不要 system 消息，不能偷偷补一条。"""
    messages = [{"role": "user", "content": "hi"}]

    result = _ensure_system_prompt(messages, None)

    assert result == messages
    assert all(message["role"] != "system" for message in result)


def test_ensure_system_prompt_keeps_an_existing_system_message() -> None:
    """调用方自己给了 system 消息时不要重复插入。

    重复插入的症状很隐蔽：模型收到两条 system，一条说「只能读工作目录」，
    一条说别的，它会挑一条听，行为变得时好时坏。
    """
    messages = [
        {"role": "system", "content": "你自己写的"},
        {"role": "user", "content": "hi"},
    ]

    result = _ensure_system_prompt(messages, DEFAULT_SYSTEM_PROMPT)

    assert len(result) == 2
    assert result[0]["content"] == "你自己写的"


def test_ensure_system_prompt_does_not_mutate_the_input() -> None:
    """返回的是副本 —— 原地改会让调用方下一次重试时拿到被污染的历史。"""
    messages = [{"role": "user", "content": "hi"}]

    result = _ensure_system_prompt(messages, DEFAULT_SYSTEM_PROMPT)

    assert len(messages) == 1
    assert len(result) == 2


# ============================================================ 审批等待的异常分支


async def test_wait_for_approval_maps_timeout_to_unavailable() -> None:
    """超时必须是 `unavailable`（拒绝侧），不是 `allowed-once`（放行侧）。"""
    broker = ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    outcome = await loop._wait_for_approval(
        broker, request_id=request_id, future=future, timeout_s=0.01
    )

    assert outcome == "unavailable"
    assert broker.pending_count() == 0


async def test_wait_for_approval_maps_unexpected_exceptions_to_unavailable() -> None:
    """内部异常也是拒绝。这条是 fail-closed 的最后一道：任何「看不懂的情况」
    都不能变成放行。"""
    broker = ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")
    future.set_exception(RuntimeError("登记处内部炸了"))

    outcome = await loop._wait_for_approval(
        broker, request_id=request_id, future=future, timeout_s=5.0
    )

    assert outcome == "unavailable"
    assert broker.pending_count() == 0


async def test_wait_for_approval_cancels_the_entry_when_its_own_task_is_cancelled() -> None:
    """等审批的协程被 cancel 时，先把条目从 broker 摘掉再抛。

    否则前端断开后那张单子一直挂在字典里，用户后来点「允许一次」还会
    `set_result` 成功 —— 但等它的协程早就不在了。
    """
    broker = ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    async def wait() -> None:
        await loop._wait_for_approval(broker, request_id=request_id, future=future, timeout_s=60.0)

    task = asyncio.create_task(wait())
    await asyncio.sleep(0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.pending_count() == 0


# ============================================================ max_steps 校验


async def test_run_agent_rejects_a_zero_step_budget() -> None:
    """`max_steps=0` 当场拒绝，不要跑一轮再停在半路。

    跑一轮的症状是「模型思考了、工具调了、但用户什么都没看到」，看起来像挂死。
    这个校验在函数入口，所以 client / registry 传 None 也不会走到。
    """
    registry = ToolRegistry()

    with pytest.raises(ValueError, match="max_steps"):
        async for _ in run_agent(
            client=None,  # type: ignore[arg-type]
            registry=registry,
            messages=[{"role": "user", "content": "hi"}],
            max_steps=0,
        ):
            pass
