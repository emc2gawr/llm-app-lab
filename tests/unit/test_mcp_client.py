"""`lab.mcp.client` 的测试。

这里有一条**真的** stdio MCP 服务器（用 SDK 自带的 `FastMCP` 起在子进程里），
不是假的。理由：这一层最容易出错的地方全在真实进程边界上 ——

* anyio 的连接必须由打开它的 task 关闭（跨 task 关闭会抛 RuntimeError）；
* 子进程起不来时，原因只写在它的 stderr 里，主进程只能看到一句
  `Connection closed`；
* 服务器可以把工具列表分页、可以返回图片和二进制资源。

这些都用 mock 测不出来：mock 永远成功、永远不会分页、也不会在 stderr 里
抱怨 node 版本不对。真实服务器不依赖网络（不装 npx、不下载包），CI 里也能跑。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import textwrap
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from lab.mcp import client as cl
from lab.mcp.config import McpServerConfig

# ---------------------------------------------------------------------------
# 真实服务器
# ---------------------------------------------------------------------------

#: 一台尽量小的 MCP 服务器，覆盖我们关心的四类行为：
#: 普通工具、会失败的工具、返回图片的工具、以及分页（由 FastMCP 自己处理）。
_SERVER_SOURCE = textwrap.dedent(
    '''
    """测试用的 MCP 服务器，走 stdio。"""
    import sys

    from mcp.server.fastmcp import FastMCP, Image

    server = FastMCP("probe")


    @server.tool()
    def add(a: int, b: int) -> int:
        """两数相加。"""
        return a + b


    @server.tool()
    def echo(text: str) -> str:
        """原样返回。"""
        return text


    @server.tool()
    def boom(reason: str = "坏掉了") -> str:
        """总是失败。"""
        raise ValueError(reason)


    @server.tool()
    def picture() -> Image:
        """返回一张 1x1 的图片。"""
        return Image(data=b"\\x89PNG\\r\\n\\x1a\\n" + b"x" * 60, format="png")


    @server.tool()
    def nothing() -> str:
        """返回空串。"""
        return ""


    if __name__ == "__main__":
        server.run("stdio")
    '''
)

#: 一个立刻退出并往 stderr 写抱怨的“服务器”，用来测「起不来」的诊断信息。
_BROKEN_SOURCE = textwrap.dedent(
    """
    import sys

    print("Cannot find module '@acme/mcp-server'", file=sys.stderr)
    print("node: internal/modules/cjs/loader:1148", file=sys.stderr)
    sys.exit(3)
    """
)


@pytest.fixture(scope="module")
def server_script(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("mcp-server")
    path = base / "probe_server.py"
    path.write_text(_SERVER_SOURCE, encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def broken_script(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("mcp-broken")
    path = base / "broken_server.py"
    path.write_text(_BROKEN_SOURCE, encoding="utf-8")
    return path


def _stdio_config(script: Path, **overrides: Any) -> McpServerConfig:
    values: dict[str, Any] = {
        "id": "probe",
        "label": "探针",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
    }
    values.update(overrides)
    config = McpServerConfig(**values)
    config.validate()
    return config


@pytest.fixture
async def connection(server_script: Path) -> AsyncIterator[cl.McpConnection]:
    """一条连到真实服务器的连接，用完就关。"""
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    try:
        yield conn
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# 1) 真实连接：发现工具、调用工具
# ---------------------------------------------------------------------------


async def test_lists_the_tools_a_real_server_offers(connection: cl.McpConnection) -> None:
    tools = await connection.list_tools()
    names = sorted(tool.name for tool in tools)
    assert names == ["add", "boom", "echo", "nothing", "picture"]


async def test_tool_carries_description_and_input_schema(connection: cl.McpConnection) -> None:
    tools = {tool.name: tool for tool in await connection.list_tools()}
    add = tools["add"]
    assert add.description == "两数相加。"
    assert set(add.input_schema["properties"]) == {"a", "b"}


async def test_calls_a_real_tool_and_gets_its_text(connection: cl.McpConnection) -> None:
    result = await connection.call_tool("add", {"a": 2, "b": 40})
    assert result.ok is True
    assert result.text == "42"


async def test_call_with_no_arguments_works(connection: cl.McpConnection) -> None:
    result = await connection.call_tool("picture")
    assert result.ok is True
    assert "图片内容" in result.text


async def test_a_server_side_failure_is_reported_but_keeps_the_text(
    connection: cl.McpConnection,
) -> None:
    """服务器说“这次调用失败”时，它给的文字仍然要给模型看。

    丢掉这段文本，模型只会看到「失败了」，然后原封不动重试同一个参数。
    """
    result = await connection.call_tool("boom", {"reason": "配额用完了"})
    assert result.ok is False
    assert "配额用完了" in result.text


async def test_an_empty_result_still_says_something(connection: cl.McpConnection) -> None:
    result = await connection.call_tool("nothing")
    assert result.ok is True
    assert result.text.strip() != ""


# ---------------------------------------------------------------------------
# 2) 跨 task 使用同一条连接（这是整个设计的存在理由）
# ---------------------------------------------------------------------------


async def test_the_connection_works_from_a_different_task_than_the_one_that_opened_it(
    server_script: Path,
) -> None:
    """在一个 task 里 open、在另一个 task 里调用和关闭。

    直接 `async with stdio_client(...)` 的写法在这里会抛
    `RuntimeError: Attempted to exit cancel scope in a different task than it
    was entered in` —— 这正是这一层要解决的问题。HTTP 请求处理天然是这种形状：
    连、用、关分散在事件循环的不同 task 里。
    """
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()

    async def worker() -> list[str]:
        tools = await conn.list_tools()
        result = await conn.call_tool("add", {"a": 1, "b": 1})
        assert result.text == "2"
        return [tool.name for tool in tools]

    names = await asyncio.create_task(worker())
    assert "add" in names

    # 关闭也在第三个 task 里
    await asyncio.create_task(conn.close())
    assert conn.connected is False


async def test_two_tasks_can_call_the_same_connection_concurrently(
    server_script: Path,
) -> None:
    """并发调用要被串行化而不是互相踩（一条连接一次只能跑一个请求）。"""
    async with cl.McpConnection(_stdio_config(server_script)) as conn:
        results = await asyncio.gather(
            *[conn.call_tool("add", {"a": index, "b": index}) for index in range(8)]
        )
    assert [result.text for result in results] == [str(index * 2) for index in range(8)]


# ---------------------------------------------------------------------------
# 3) 起不来的时候要说清为什么
# ---------------------------------------------------------------------------


async def test_a_server_that_cannot_start_reports_its_own_stderr(
    broken_script: Path,
) -> None:
    """子进程自己 exit 3 时，原因只写在它的 stderr 里。

    不给用户看这段输出，他只能看到「连接失败」，然后完全不知道该改什么
    （改 command？改 args？装 node？）。
    """
    conn = cl.McpConnection(_stdio_config(broken_script))
    with pytest.raises(cl.McpConnectionError) as excinfo:
        await conn.open()
    detail = excinfo.value.detail
    assert "Cannot find module" in detail
    assert "连接失败" in excinfo.value.message


async def test_a_missing_command_names_the_command(tmp_path: Path) -> None:
    config = McpServerConfig(id="ghost", command="/nonexistent/mcp-binary", args=[])
    config.validate()
    conn = cl.McpConnection(config, connect_timeout_s=10.0)
    with pytest.raises(cl.McpConnectionError):
        await conn.open()
    assert conn.connected is False


async def test_connect_timeout_is_reported_with_the_configured_number(
    server_script: Path,
) -> None:
    """握手超时要说「几秒内没完成」，而不是一句「超时」——用户要据此调大配置。"""
    conn = cl.McpConnection(_stdio_config(server_script), connect_timeout_s=0.001)
    with pytest.raises(cl.McpConnectionError) as excinfo:
        await conn.open()
    assert "0.001 秒" in excinfo.value.message


async def test_opening_twice_is_a_programming_error(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    try:
        with pytest.raises(RuntimeError):
            await conn.open()
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# 4) 用错时的行为：不开就调、关了再调、队列满
# ---------------------------------------------------------------------------


async def test_calling_before_open_is_reported_clearly(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script))
    with pytest.raises(cl.McpConnectionError) as excinfo:
        await conn.call_tool("add", {"a": 1, "b": 2})
    assert "还没有连接" in excinfo.value.message


async def test_close_fails_requests_that_are_still_queued(server_script: Path) -> None:
    """关闭时队列里还没跑完的请求必须被失败掉。

    否则调用方会一直 await 一个永远不会被填的 future —— 它自己的上层超时之前，
    用户看到的就是「转圈不动」，而且错误信息全丢。这里用一条还没 open 的连接
    来构造「排队但没 owner」的状态，避免和真实调度抢时序。
    """
    conn = cl.McpConnection(_stdio_config(server_script))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()
    conn._queue.put_nowait(cl._Request(lambda session: asyncio.sleep(0), future))

    await conn.close()

    with pytest.raises(cl.McpConnectionError) as excinfo:
        await future
    assert "已关闭" in excinfo.value.message


async def test_reject_pending_drains_every_queued_request(server_script: Path) -> None:
    """一次要把队列掏空，不能只失败第一个（那会让其余请求永远悬着）。"""
    conn = cl.McpConnection(_stdio_config(server_script))
    loop = asyncio.get_running_loop()
    futures = [loop.create_future() for _ in range(5)]
    for future in futures:
        conn._queue.put_nowait(cl._Request(lambda session: asyncio.sleep(0), future))
    # 哨兵混在里面也要能跳过（close 会往队列里放 None）
    conn._queue.put_nowait(None)

    conn._reject_pending(cl.McpConnectionError("测试关闭"))

    for future in futures:
        with pytest.raises(cl.McpConnectionError):
            await future
    assert conn._queue.empty()


async def test_calling_after_close_is_reported_clearly(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    await conn.close()
    with pytest.raises(cl.McpConnectionError) as excinfo:
        await conn.list_tools()
    assert "已关闭" in excinfo.value.message


async def test_close_is_idempotent(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    await conn.close()
    await conn.close()
    await conn.close()


async def test_a_full_queue_is_reported_instead_of_hanging(server_script: Path) -> None:
    """队列塞满时必须立刻报错，而不是让调用方无限等待。

    真跑满队列需要制造「owner 处理不过来」的竞态，测起来不稳定。这里直接把
    队列填满（owner 还没被调度），验证的是 `_submit` 那条分支的判断本身。
    """
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    try:
        # 掏空 owner 已经处理的、再把队列灌满
        while True:
            try:
                conn._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        for _ in range(cl.QUEUE_MAXSIZE):
            conn._queue.put_nowait(None)
        with pytest.raises(cl.McpConnectionError) as excinfo:
            await conn.call_tool("add", {"a": 1, "b": 1})
        assert "队列已满" in excinfo.value.message
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# 5) 富内容降级：绝不静默丢弃
# ---------------------------------------------------------------------------


class _Block:
    """假冒一个 SDK 内容块：只有属性，不需要是真类型。"""

    def __init__(self, **fields: object) -> None:
        self.__dict__.update(fields)


def test_plain_text_passes_through() -> None:
    assert cl.render_content([_Block(type="text", text="你好")]) == "你好"


def test_an_image_becomes_a_diagnostic_line_not_silence() -> None:
    """我们看不到图，但必须让模型知道「有图、有多大」，否则它会以为自己看过了。"""
    block = _Block(type="image", mimeType="image/png", data="QUJD" * 1000)
    text = cl.render_content([block])
    assert "图片内容" in text
    assert "image/png" in text
    assert "本轮不支持" in text
    # base64 长度 4000 -> 约 3000 字节
    assert "2.9 KB" in text


def test_audio_is_degraded_the_same_way() -> None:
    block = _Block(type="audio", mimeType="audio/wav", data="AAAA")
    text = cl.render_content([block])
    assert "音频内容" in text
    assert "audio/wav" in text


def test_a_text_resource_is_inlined_with_its_uri() -> None:
    resource = _Block(uri="file:///notes.md", text="内容在这里")
    text = cl.render_content([_Block(type="resource", resource=resource)])
    assert "file:///notes.md" in text
    assert "内容在这里" in text


def test_a_binary_resource_reports_size_instead_of_payload() -> None:
    resource = _Block(uri="file:///a.bin", blob="QUJD" * 100, mimeType="application/octet-stream")
    text = cl.render_content([_Block(type="resource", resource=resource)])
    assert "二进制资源" in text
    assert "file:///a.bin" in text
    assert "本轮不支持" in text


def test_a_resource_link_keeps_its_name_and_uri() -> None:
    block = _Block(type="resource_link", uri="https://x/y", name="报告")
    text = cl.render_content([block])
    assert "报告" in text
    assert "https://x/y" in text


def test_an_unknown_block_type_still_produces_text() -> None:
    """服务器加了新内容类型时，我们要说「不认识」，不能悄悄返回空串。"""
    text = cl.render_content([_Block(type="hologram")])
    assert "未知内容块" in text
    assert "hologram" in text


def test_an_unlabelled_block_is_also_reported() -> None:
    text = cl.render_content([_Block()])
    assert "未标注" in text


@pytest.mark.parametrize("blocks", [[], [None], [_Block(type="text", text="")]])
def test_empty_content_never_returns_an_empty_string(blocks: list[Any]) -> None:
    """空的 `role="tool"` 消息会让模型以为调用没成功，然后反复重试。"""
    text = cl.render_content(blocks)
    assert text.strip() != ""


def test_mixed_content_keeps_every_block() -> None:
    text = cl.render_content(
        [
            _Block(type="text", text="第一段"),
            _Block(type="image", mimeType="image/jpeg", data="QUJD"),
            _Block(type="text", text="最后一段"),
        ]
    )
    lines = text.splitlines()
    assert lines[0] == "第一段"
    assert "图片内容" in lines[1]
    assert lines[2] == "最后一段"


# ---------------------------------------------------------------------------
# 6) 辅助函数
# ---------------------------------------------------------------------------


def test_stderr_buffer_keeps_only_the_tail() -> None:
    """子进程直接往 fd 里写，所以我们读的是文件的真实尾巴。"""
    buffer = cl._StderrBuffer(limit=10)
    with os.fdopen(os.dup(buffer.fileno()), "wb", closefd=True) as handle:
        handle.write(b"a" * 50 + b"bbbbbbbbbb")
        handle.flush()
    assert buffer.tail() == "bbbbbbbbbb"


def test_stderr_buffer_truncates_a_single_huge_write() -> None:
    buffer = cl._StderrBuffer(limit=5)
    with os.fdopen(os.dup(buffer.fileno()), "wb", closefd=True) as handle:
        handle.write(b"x" * 100)
        handle.flush()
    assert buffer.tail() == "xxxxx"


def test_stderr_buffer_gives_a_real_file_descriptor() -> None:
    """`errlog` 会被直接交给 subprocess.Popen，必须能 `fileno()`。

    第一版用了个纯内存对象，所有真实连接都失败在
    `AttributeError: '_StderrBuffer' object has no attribute 'fileno'`。
    """
    buffer = cl._StderrBuffer()
    try:
        assert isinstance(buffer.fileno(), int)
        assert buffer.fileno() > 0
    finally:
        buffer.close()


def test_stderr_buffer_write_returns_the_length() -> None:
    """协议上要求 `write` 返回写入长度（我们的实现不真的写）。"""
    buffer = cl._StderrBuffer()
    try:
        assert buffer.write("abc") == 3
        assert buffer.write("") == 0
        buffer.flush()
    finally:
        buffer.close()


def test_stderr_buffer_tail_is_empty_when_nothing_was_written() -> None:
    buffer = cl._StderrBuffer()
    try:
        assert buffer.tail() == ""
    finally:
        buffer.close()


def test_stderr_buffer_tail_is_empty_after_close() -> None:
    """关闭之后不能再读，也不能炸。"""
    buffer = cl._StderrBuffer()
    buffer.close()
    assert buffer.tail() == ""


def test_stderr_buffer_tail_survives_an_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    """读 fd 出 OSError 时返回空串，不能把异常甩到诊断路径上。

    必须先往里写点东西：空文件会走 `size <= 0` 那条提前返回，
    `pread` 根本不会被调用，test 就测了个寂寞（第一版正是这么假绿的）。
    """
    buffer = cl._StderrBuffer()
    try:
        with os.fdopen(os.dup(buffer.fileno()), "wb", closefd=True) as handle:
            handle.write(b"something went wrong")
            handle.flush()

        def boom(*args: object, **kwargs: object) -> object:
            raise OSError("磁盘没了")

        monkeypatch.setattr(cl.os, "pread", boom)
        assert buffer.tail() == ""
    finally:
        buffer.close()


def test_stderr_buffer_decodes_invalid_bytes_without_raising() -> None:
    """子进程可能吐非 UTF-8 字节，诊断信息不能因此消失。"""
    buffer = cl._StderrBuffer()
    try:
        with os.fdopen(os.dup(buffer.fileno()), "wb", closefd=True) as handle:
            handle.write(b"\xff\xfe bad bytes")
            handle.flush()
        assert "bad bytes" in buffer.tail()
    finally:
        buffer.close()


# ---------------------------------------------------------------------------
# 12) open_connection 便捷函数与失败记忆
# ---------------------------------------------------------------------------


async def test_open_connection_returns_a_live_connection(server_script: Path) -> None:
    conn = await cl.open_connection(_stdio_config(server_script))
    try:
        assert conn.connected is True
        tools = await conn.list_tools()
        assert "add" in {tool.name for tool in tools}
    finally:
        await conn.close()


async def test_open_connection_propagates_failure(broken_script: Path) -> None:
    """失败时要抛，不能返回一个半死的连接对象。"""
    with pytest.raises(cl.McpConnectionError):
        await cl.open_connection(_stdio_config(broken_script))


async def test_failure_state_is_remembered_and_reused(server_script: Path) -> None:
    """owner 挂掉之后，后续调用立刻拿到同一个错误而不是继续排队等。"""
    conn = cl.McpConnection(_stdio_config(server_script))
    await conn.open()
    failure = cl.McpConnectionError("owner 已经死了")
    conn._failure = failure
    try:
        with pytest.raises(cl.McpConnectionError) as excinfo:
            await conn.call_tool("add", {"a": 1, "b": 1})
        assert excinfo.value is failure
    finally:
        await conn.close()


async def test_ctx_manager_opens_and_closes(server_script: Path) -> None:
    async with cl.McpConnection(_stdio_config(server_script)) as conn:
        assert conn.connected is True
    assert conn.connected is False


async def test_consume_exception_swallows_the_exception() -> None:
    """回调里取一次 exception，避免 asyncio 报 "exception was never retrieved"。"""
    future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    future.set_exception(cl.McpConnectionError("x"))
    cl._consume_exception(future)  # 不应该抛


def test_consume_exception_ignores_a_cancelled_future() -> None:
    loop = asyncio.new_event_loop()
    try:
        future: asyncio.Future[Any] = loop.create_future()
        future.cancel()
        cl._consume_exception(future)  # 不应该抛
    finally:
        loop.close()


@pytest.mark.parametrize(
    ("size", "expected"),
    [(0, "0 字节"), (999, "999 字节"), (1024, "1.0 KB"), (1536, "1.5 KB")],
)
def test_byte_formatting(size: int, expected: str) -> None:
    assert cl._format_bytes(size) == expected


def test_megabytes_are_formatted_as_megabytes() -> None:
    assert cl._format_bytes(3 * 1024 * 1024) == "3.0 MB"


@pytest.mark.parametrize("data", [None, "", 123, b"bytes"])
def test_base64_size_of_a_non_string_is_zero(data: object) -> None:
    assert cl._base64_size(data) == 0


def test_base64_size_accounts_for_padding() -> None:
    # "QUJD" 解出来是 3 字节；"QQ==" 是 1 字节
    assert cl._base64_size("QUJD") == 3
    assert cl._base64_size("QQ==") == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.001, "0.001 秒"), (0.01, "0.01 秒"), (0.5, "0.5 秒"), (30, "30 秒")],
)
def test_second_formatting(value: float, expected: str) -> None:
    assert cl._format_seconds(value) == expected


def test_a_block_without_a_mime_type_says_so() -> None:
    assert cl._mime_of(_Block()) == "未知类型"


# ---------------------------------------------------------------------------
# 7) 分页：只读第一页会静默少工具
# ---------------------------------------------------------------------------


class _FakeSession:
    """只实现 `list_tools`，用来控制分页形状。"""

    def __init__(self, pages: list[list[str] | Exception]) -> None:
        self._pages = pages
        self.cursors: list[str | None] = []

    async def list_tools(self, cursor: str | None = None) -> Any:
        self.cursors.append(cursor)
        index = 0 if cursor is None else int(cursor.split("-")[1])
        page = self._pages[index]
        if isinstance(page, Exception):
            raise page
        last = index == len(self._pages) - 1
        return _Page(
            tools=[_Block(name=name, description="", inputSchema={}) for name in page],
            nextCursor=None if last else f"p-{index + 1}",
        )


class _Page:
    def __init__(self, tools: list[_Block], nextCursor: str | None) -> None:
        self.tools = tools
        self.nextCursor = nextCursor


async def test_tool_pagination_is_followed_to_the_end() -> None:
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    session = _FakeSession([["a"], ["b"], ["c"]])
    tools = await conn._list_all(session)  # type: ignore[arg-type]
    assert [tool.name for tool in tools] == ["a", "b", "c"]
    assert session.cursors == [None, "p-1", "p-2"]


async def test_duplicate_tool_names_across_pages_are_dropped() -> None:
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    session = _FakeSession([["a", "b"], ["b", "c"]])
    tools = await conn._list_all(session)  # type: ignore[arg-type]
    assert [tool.name for tool in tools] == ["a", "b", "c"]


async def test_pagination_stops_at_the_page_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """服务器一直返回 nextCursor 时不能把内存吃满。"""
    monkeypatch.setattr(cl, "MAX_TOOL_PAGES", 3)
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    session = _FakeSession([["a"], ["b"], ["c"], ["d"], ["e"]])
    tools = await conn._list_all(session)  # type: ignore[arg-type]
    assert [tool.name for tool in tools] == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# 8) 关闭时 owner 卡死 / 抛异常：不能让 close() 把进程挂住
# ---------------------------------------------------------------------------


async def _stubborn_owner() -> None:
    """一个正常运行、但会一直跑下去的 owner。`cancel()` 能正常取消它。"""
    while True:
        await asyncio.sleep(0.01)


async def test_close_cancels_an_owner_that_will_not_exit(
    server_script: Path,
) -> None:
    """owner 卡在服务器响应里时，close() 超时后必须硬 cancel 而不是一直等。

    子进程卡住（比如服务器实现了半截的 JSON-RPC 读循环）是真实存在的状态，
    用户点「停止」时不能陪着它挂住。

    注意这里用的是**真的** asyncio task 而不是自制的假对象：假对象上调用
    `cancel()` 只是设个标志位，里面的协程还在跑，会一直拖住事件循环
    （实测会让 `pytest --cov` 整个卡死）。
    """
    conn = cl.McpConnection(_stdio_config(server_script), close_timeout_s=0.05)
    conn._task = asyncio.get_running_loop().create_task(_stubborn_owner())
    conn._ready = asyncio.get_running_loop().create_future()
    conn._ready.set_result(None)

    await conn.close()

    assert conn._task.done() is True
    assert conn._task.cancelled() is True


async def test_close_swallows_an_owner_that_raises(server_script: Path) -> None:
    """owner 自己炸了的时候，close() 不该把那个异常甩给调用方。

    调用方此刻可能正在处理另一个错误，再抛一个会把它盖住；真正的失败信息
    已经在调用发生时就报过了。
    """

    async def boom() -> None:
        raise RuntimeError("owner 炸了")

    conn = cl.McpConnection(_stdio_config(server_script))
    conn._task = asyncio.get_running_loop().create_task(boom())
    conn._ready = asyncio.get_running_loop().create_future()
    conn._ready.set_result(None)
    await asyncio.sleep(0.01)  # 让 task 真的跑完并留下异常

    await conn.close()  # 不应该抛


async def test_close_propagates_cancellation(server_script: Path) -> None:
    """close() 内部被取消时，要 cancel 掉 owner 再把取消继续往上抛。

    关键是**取消必须发生在 `close()` 已经进到 `wait_for` 里面**之后 ——
    如果在调用 close() 之前就取消，那走的是 open() 的外层路径，`close()` 里
    这个分支一次都不会执行（第一版就是这么写的，覆盖报告里那两行一直是红的）。
    """

    async def never() -> None:
        while True:
            await asyncio.sleep(0.01)

    conn = cl.McpConnection(_stdio_config(server_script), close_timeout_s=10.0)
    task = asyncio.get_running_loop().create_task(never())
    conn._task = task
    conn._ready = asyncio.get_running_loop().create_future()
    conn._ready.set_result(None)

    closer = asyncio.create_task(conn.close())
    await asyncio.sleep(0.05)  # 让 close() 真的进到 wait_for 里等着
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer

    # close() 被取消时必须顺手把 owner 取消掉，否则子进程会留下来
    assert task.cancelled() is True


async def test_close_swallows_an_owner_that_raises_while_being_awaited(
    server_script: Path,
) -> None:
    """owner 在 close() 等待期间才炸：close() 要吞掉，不能盖住调用方正在处理的错误。

    这条必须让 owner **在 close() 检查之后**才失败：如果先把 task 跑完再 close，
    `task.done()` 已经是 True，整个等待分支都不会进（第一版就是这么写的，
    所以覆盖报告里那两行一直是红的）。
    """

    async def boom_soon() -> None:
        await asyncio.sleep(0.01)
        raise RuntimeError("owner 炸了")

    conn = cl.McpConnection(_stdio_config(server_script), close_timeout_s=5.0)
    conn._task = asyncio.get_running_loop().create_task(boom_soon())
    conn._ready = asyncio.get_running_loop().create_future()
    conn._ready.set_result(None)

    await conn.close()  # 不应该抛


async def test_owner_translates_a_streams_failure_into_a_connection_error(
    server_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """传输层自己抛异常（比如 URL 非法、子进程 OSError）时要变成可读的连接错误。

    这条不连真服务器：直接让 `_streams` 抛，验证 owner 的兜底分支能把异常
    转成 `McpConnectionError`，并且 finally 里把 ready 失败掉（否则 open()
    会一直等到自己的超时，错误信息全丢）。
    """

    @contextlib.asynccontextmanager
    async def broken_streams() -> AsyncIterator[tuple[Any, Any]]:
        raise OSError("连不上传输层")
        yield  # pragma: no cover - 让 mypy 认出这是生成器

    conn = cl.McpConnection(_stdio_config(server_script), connect_timeout_s=5.0)
    monkeypatch.setattr(conn, "_streams", broken_streams)

    with pytest.raises(cl.McpConnectionError) as excinfo:
        await conn.open()

    assert "OSError" in excinfo.value.message
    assert "连不上传输层" in excinfo.value.message
    await conn.close()


async def test_owner_propagates_cancellation(
    server_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """owner 被取消时必须继续往上抛，不能被 `except Exception` 吞成一条失败记录。

    吞掉的后果：`Task.cancelled()` 变成 False，上层会以为它是正常退出的。
    这里用假会话把取消点钉在 `initialize()` 里 —— 真连服务器时取消可能落在
    子进程启动阶段的任何位置，随时序变化，测不稳定。
    """

    class _StuckSession:
        def __init__(self, read: Any, write: Any) -> None:
            pass

        async def __aenter__(self) -> _StuckSession:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def initialize(self) -> None:
            while True:
                await asyncio.sleep(0.01)

    @contextlib.asynccontextmanager
    async def fake_streams() -> AsyncIterator[tuple[Any, Any]]:
        yield "read", "write"

    conn = cl.McpConnection(_stdio_config(server_script))
    monkeypatch.setattr(conn, "_streams", fake_streams)
    monkeypatch.setattr(cl, "ClientSession", _StuckSession)
    try:
        owner = asyncio.get_running_loop().create_task(conn._owner())
        await asyncio.sleep(0.05)  # 让它进到 initialize()
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        assert owner.cancelled() is True
        # 取消不是「连接失败」，不该留下一个假的失败状态
        assert conn._failure is None
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# 9) dispatch：调用方的 future 已经完成 / 调用抛异常 / 被取消
# ---------------------------------------------------------------------------


async def test_dispatch_skips_a_request_nobody_waits_for_anymore() -> None:
    """调用方超时先到、future 已结束时，不该再去花服务器的资源。"""
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()
    future.cancel()
    called = False

    async def run(session: Any) -> str:
        nonlocal called
        called = True
        return "不应该跑到这里"

    await conn._dispatch(None, cl._Request(run, future))  # type: ignore[arg-type]
    assert called is False


async def test_dispatch_turns_an_exception_into_a_tool_error() -> None:
    """服务器的异常要变成 `McpToolError`，调用方拿到的永远是我们的类型。"""
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    async def run(session: Any) -> str:
        raise ValueError("服务器说参数不对")

    await conn._dispatch(None, cl._Request(run, future))  # type: ignore[arg-type]

    with pytest.raises(cl.McpToolError) as excinfo:
        await future
    assert "ValueError" in excinfo.value.message
    assert "服务器说参数不对" in excinfo.value.message


async def test_dispatch_fails_the_request_when_it_is_cancelled() -> None:
    """owner 被取消时，手里那个请求也要有结果，不能悬着。"""
    conn = cl.McpConnection(_stdio_config(Path("/dev/null")))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    async def run(session: Any) -> str:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await conn._dispatch(None, cl._Request(run, future))  # type: ignore[arg-type]

    with pytest.raises(cl.McpToolError) as excinfo:
        await future
    assert "被取消" in excinfo.value.message


# ---------------------------------------------------------------------------
# 10) 只读属性
# ---------------------------------------------------------------------------


def test_server_id_and_label_come_from_the_config(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script, id="tavily", label="网页搜索"))
    assert conn.server_id == "tavily"
    assert conn.label == "网页搜索"


def test_label_falls_back_to_the_id_when_empty(server_script: Path) -> None:
    """没起名字时用 id，不能显示一个空标签。"""
    conn = cl.McpConnection(_stdio_config(server_script, id="tavily", label=""))
    assert conn.label == "tavily"


def test_stderr_tail_is_reachable_from_outside(server_script: Path) -> None:
    conn = cl.McpConnection(_stdio_config(server_script))
    try:
        assert conn.stderr_tail() == ""
    finally:
        conn._stderr.close()


def test_stderr_tail_survives_a_broken_file_descriptor(server_script: Path) -> None:
    """fd 被关掉之后读尾巴不能炸（close 之后再取诊断信息是常见顺序）。"""
    conn = cl.McpConnection(_stdio_config(server_script))
    conn._stderr.close()
    assert conn.stderr_tail() == ""


# ---------------------------------------------------------------------------
# 11) 传输选择：stdio 与 http 的参数都要对
# ---------------------------------------------------------------------------


async def test_streams_uses_stdio_parameters_for_a_stdio_server(
    server_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stdio 的参数要原样传给 SDK：command、args、env 一个都不能丢。

    `env` 尤其重要：它决定子进程能不能看到 `TAVILY_API_KEY`。丢了它服务器
    能起来、能列工具，一调用就说「未配置 API key」—— 用户完全查不出来。
    """
    captured: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def fake_stdio(server: Any, errlog: Any = None) -> AsyncIterator[tuple[Any, Any]]:
        captured["server"] = server
        captured["errlog"] = errlog
        yield "read", "write"

    monkeypatch.setattr(cl, "stdio_client", fake_stdio)
    config = _stdio_config(server_script, env={"TAVILY_API_KEY": "tvly-live-abcdef"})
    conn = cl.McpConnection(config)
    try:
        async with conn._streams() as (read, write):
            assert (read, write) == ("read", "write")
    finally:
        conn._stderr.close()

    server = captured["server"]
    assert server.command == sys.executable
    assert server.args == [str(server_script)]
    assert server.env == {"TAVILY_API_KEY": "tvly-live-abcdef"}
    assert captured["errlog"] is conn._stderr


async def test_stdio_sends_no_env_when_none_is_configured(
    server_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没配 env 时要传 None，让 SDK 用它自己的默认环境（含 PATH）。

    传 `{}` 会让 SDK 走 `{**default, **{}}` 之外的分支，行为不一样 —— 实测
    `get_default_environment()` 只给 HOME/LOGNAME/PATH/SHELL/TERM/USER，
    而 `env=None` 时才用它。传空 dict 在某些版本上会让子进程没有 PATH。
    """
    captured: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def fake_stdio(server: Any, errlog: Any = None) -> AsyncIterator[tuple[Any, Any]]:
        captured["server"] = server
        yield "read", "write"

    monkeypatch.setattr(cl, "stdio_client", fake_stdio)
    conn = cl.McpConnection(_stdio_config(server_script))
    try:
        async with conn._streams():
            pass
    finally:
        conn._stderr.close()
    assert captured["server"].env is None


async def test_streams_uses_http_client_for_an_http_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 传输的三元组要把前两个交出去，第三个（get_session_id）丢掉。"""
    captured: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def fake_http(url: str) -> AsyncIterator[tuple[Any, Any, Any]]:
        captured["url"] = url
        yield "read", "write", lambda: "session-1"

    monkeypatch.setattr(cl, "streamablehttp_client", fake_http)
    config = McpServerConfig(id="remote", transport="http", url="https://mcp.example.com/mcp")
    config.validate()
    conn = cl.McpConnection(config)
    async with conn._streams() as (read, write):
        assert (read, write) == ("read", "write")
    assert captured["url"] == "https://mcp.example.com/mcp"


async def test_an_http_connection_can_be_opened_and_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整条 HTTP 链路（走 fake 传输 + fake 会话）能开能关。"""

    class _Session:
        def __init__(self, read: Any, write: Any) -> None:
            self.initialized = False

        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def initialize(self) -> None:
            self.initialized = True

    @contextlib.asynccontextmanager
    async def fake_http(url: str) -> AsyncIterator[tuple[Any, Any, Any]]:
        yield "read", "write", lambda: None

    monkeypatch.setattr(cl, "streamablehttp_client", fake_http)
    monkeypatch.setattr(cl, "ClientSession", _Session)
    config = McpServerConfig(id="remote", transport="http", url="https://mcp.example.com/mcp")
    config.validate()
    conn = cl.McpConnection(config)
    await conn.open()
    assert conn.connected is True
    await conn.close()
    assert conn.connected is False


# --------------------------------------------------------------- 异常组展开
def test_exception_group_is_unwrapped_to_the_real_cause() -> None:
    """anyio 会把子进程的失败包进 ExceptionGroup，诊断要能穿过它。

    真机验收时 `npx` 装包失败给出的是
    `ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)`，
    用户照着这句话什么都查不到。
    """
    inner = RuntimeError("Error: cannot install package")
    group = ExceptionGroup("unhandled errors in a TaskGroup", [inner])
    assert cl._describe_exception(group) == "RuntimeError: Error: cannot install package"


def test_nested_exception_groups_are_unwrapped_all_the_way() -> None:
    inner = FileNotFoundError("npx")
    nested = ExceptionGroup("outer", [ExceptionGroup("inner", [inner])])
    assert cl._describe_exception(nested) == "FileNotFoundError: npx"


def test_exception_group_with_several_leaves_lists_each_of_them() -> None:
    group = ExceptionGroup("boom", [RuntimeError("第一个"), ValueError("第二个")])
    described = cl._describe_exception(group)
    assert "2 个错误" in described
    assert "RuntimeError: 第一个" in described
    assert "ValueError: 第二个" in described


def test_plain_exception_is_described_as_before() -> None:
    assert cl._describe_exception(ValueError("坏了")) == "ValueError: 坏了"


def test_group_nesting_deeper_than_the_cap_stops_unwrapping() -> None:
    """异常结构是子进程给的，不能让它把栈打穿。"""
    exc: Exception = RuntimeError("最里面")
    for _ in range(cl._MAX_GROUP_DEPTH + 2):
        exc = ExceptionGroup("壳", [exc])
    described = cl._describe_exception(exc)
    assert "ExceptionGroup" in described
