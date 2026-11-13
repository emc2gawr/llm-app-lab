"""W8-B3：三个写工具的**装配**与**注册表调用路径**。

为什么不写在 `test_file_tools_write.py` 里：那里测的是文件系统语义（create 撞已存在、
edit 多处命中、delete 不删目录），这里测的是

1. 三个工具**只有在配了工作目录时才注册**，并且都标了 `kind="write"` +
   `needs_approval=True`（标错的症状是「点允许之前文件就变了」，靠文件语义测试
   永远发现不了 —— 那些测试直接调 `file_tools.write_file()`，绕过注册表）；
2. 通过 `registry.invoke()` 走一遍真实链路：`_bind_arguments` 的标量类型检查、
   `asyncio.to_thread` 的线程池、把 `FileAccessError` 翻成 `ToolResult(ok=False)`。
   这条路径上任何一环断了，模型看到的是 500 而不是一条能读的错误。

`test_file_tools_write.py` 那次「`sub/` 父目录不存在」的用例已经证明了绕过注册表
能漏掉什么：它直接调 Python 函数，所以既不知道 `description` 里有没有写
`expected_hash` 从哪来，也不知道 `needs_approval` 有没有真的挂上。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from lab.agent import file_tools
from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry

WRITE_TOOLS = ("write_file", "edit_file", "delete_file")


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    return work


async def _call(registry: ToolRegistry, name: str, **arguments: object) -> ToolResult:
    """按模型的方式调工具：参数先序列化成 JSON 文本，再交给 `invoke()`。

    直接 `registry.invoke(name, {...})` 也支持 dict，但走 JSON 那条才是模型真实
    路径 —— 参数是字符串、`replace_all` 可能是 `"true"` 而不是 `true`。
    """
    return await registry.invoke(name, json.dumps(arguments))


# ============================================================ 装配


def test_write_tools_do_not_exist_without_a_root() -> None:
    """没配工作目录时三个写工具都不注册 —— 不给模型递一个必然失败的按钮。"""
    names = set(build_default_registry().names())
    assert not (set(WRITE_TOOLS) & names)


def test_write_tools_appear_once_a_root_is_given(root: Path) -> None:
    names = set(build_default_registry(file_root=root).names())
    assert set(WRITE_TOOLS) <= names


def test_write_tools_are_write_kind(root: Path) -> None:
    """标成 read 的话，前端会把这个动作画成一次普通读取，用户看不出磁盘要变。"""
    kinds = build_default_registry(file_root=root).kinds()
    for name in WRITE_TOOLS:
        assert kinds[name] == "write"


def test_write_tools_require_approval(root: Path) -> None:
    """这三个是 B3 的全部意义所在：`needs_approval=False` 等于审批形同虚设。"""
    registry = build_default_registry(file_root=root)
    for name in WRITE_TOOLS:
        assert registry.needs_approval(name) is True


def test_read_tools_never_require_approval(root: Path) -> None:
    """读工具不要审批 —— 每次列目录都弹窗，用户两分钟就把审批点成肌肉记忆了。"""
    registry = build_default_registry(file_root=root)
    for name in ("list_directory", "read_file", "search_files"):
        assert registry.needs_approval(name) is False


def test_write_tools_declare_their_timeouts(root: Path) -> None:
    registry = build_default_registry(file_root=root)
    assert registry.timeout_for("write_file", 30.0) == file_tools.WRITE_TIMEOUT_S
    assert registry.timeout_for("edit_file", 30.0) == file_tools.EDIT_TIMEOUT_S
    assert registry.timeout_for("delete_file", 30.0) == file_tools.DELETE_TIMEOUT_S


@pytest.mark.parametrize("name", WRITE_TOOLS)
def test_write_tool_descriptions_state_the_sandbox_boundary(root: Path, name: str) -> None:
    """description 里必须写「工作目录之外的路径会返回错误」。

    W7 的 `probe-desc-ab.py` 实证过「什么时候不该用」比「能做什么」有效；
    这里再往前一步：**它会不会去试目录外的路径**，主要看这句在不在。
    """
    registry = build_default_registry(file_root=root)
    spec = next(item for item in registry.specs() if item["function"]["name"] == name)
    description = spec["function"]["description"]
    assert str(root) in description
    assert "工作目录" in description
    assert "不要尝试" in description


def test_write_file_description_explains_where_the_hash_comes_from(root: Path) -> None:
    """`expected_hash` 是 B3 的版本守卫。模型不看源码,只看这段文字 —— 不写清
    「它来自你上一次 read_file 结果里的 sha256」,模型会自己编一个值然后一直失败。"""
    registry = build_default_registry(file_root=root)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "write_file")
    description = spec["function"]["description"]
    assert "expected_hash" in description
    assert "read_file" in description
    assert "sha256" in description


def test_write_file_schema_marks_content_required(root: Path) -> None:
    """`content` 是必填。写成可选后模型会只传 path 然后困惑「为什么没写进去」。"""
    registry = build_default_registry(file_root=root)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "write_file")
    params = spec["function"]["parameters"]
    assert set(params["required"]) == {"path", "content"}
    assert params["properties"]["mode"]["default"] == "create"


def test_edit_file_schema_defaults_replace_all_to_false(root: Path) -> None:
    """默认 False 是安全侧：模型想批量替换时才显式打开。"""
    registry = build_default_registry(file_root=root)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "edit_file")
    params = spec["function"]["parameters"]
    assert params["properties"]["replace_all"]["default"] is False


# ============================================================ 注册表调用路径


async def test_write_file_through_the_registry(root: Path) -> None:
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="hello.txt", content="hello")

    assert result.ok is True
    assert (root / "hello.txt").read_text(encoding="utf-8") == "hello"
    assert result.data is not None
    assert result.data["operation"] == "create"
    assert "hello.txt" in result.content


async def test_write_file_create_refuses_an_existing_file_through_the_registry(
    root: Path,
) -> None:
    """create 撞已存在必须是 `ok=False` 且**内容一个字都不动**。

    这是 B3 最容易写错的一处：改成 `content` 直接覆盖后，`ok` 仍然是 True、
    测试里的"文件存在"断言也仍然通过，只有"内容没变"这一条会红。
    """
    target = root / "existing.txt"
    target.write_text("original", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="existing.txt", content="clobbered")

    assert result.ok is False
    assert result.error is not None and "已经存在" in result.error
    assert target.read_text(encoding="utf-8") == "original"


async def test_write_file_overwrite_requires_the_hash_through_the_registry(
    root: Path,
) -> None:
    target = root / "doc.txt"
    target.write_text("v1", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="doc.txt", content="v2", mode="overwrite")

    assert result.ok is False
    assert result.error is not None and "expected_hash" in result.error
    assert target.read_text(encoding="utf-8") == "v1"


async def test_write_file_overwrite_succeeds_with_the_right_hash(root: Path) -> None:
    target = root / "doc.txt"
    target.write_text("v1", encoding="utf-8")
    digest = file_tools._digest(b"v1")
    registry = build_default_registry(file_root=root)

    result = await _call(
        registry,
        "write_file",
        path="doc.txt",
        content="v2",
        mode="overwrite",
        expected_hash=digest,
    )

    assert result.ok is True
    assert target.read_text(encoding="utf-8") == "v2"
    assert result.data is not None
    # `operation` 报告的是**实际发生了什么**（create / update），不是入参的 mode。
    # 模型靠它判断「这次是新建还是覆盖」，两者混在一起它就会以为每次都新建。
    assert result.data["operation"] == "update"


async def test_edit_file_through_the_registry(root: Path) -> None:
    target = root / "code.py"
    target.write_text("value = 1\n", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "edit_file", path="code.py", old_string="1", new_string="42")

    assert result.ok is True
    assert target.read_text(encoding="utf-8") == "value = 42\n"
    assert result.data is not None
    assert result.data["replacements"] == 1


async def test_edit_file_ambiguous_match_is_refused_through_the_registry(root: Path) -> None:
    target = root / "code.py"
    target.write_text("x = 1\ny = 1\n", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "edit_file", path="code.py", old_string="1", new_string="2")

    assert result.ok is False
    assert result.error is not None and "2 次" in result.error
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 1\n"


async def test_delete_file_through_the_registry(root: Path) -> None:
    target = root / "junk.txt"
    target.write_text("bye", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "delete_file", path="junk.txt")

    assert result.ok is True
    assert not target.exists()
    assert result.data is not None
    assert result.data["deleted"] is True


async def test_delete_file_refuses_a_directory_through_the_registry(root: Path) -> None:
    (root / "sub").mkdir()
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "delete_file", path="sub")

    assert result.ok is False
    assert result.error is not None and "目录" in result.error
    assert (root / "sub").is_dir()


@pytest.mark.parametrize("name", WRITE_TOOLS)
async def test_write_tools_refuse_paths_outside_the_work_directory(root: Path, name: str) -> None:
    """越界必须变成 `ok=False` 而不是抛异常 —— 抛出去就是 500,模型连原因都看不到。

    三个工具各测一遍：它们共用 `resolve_in_root`,但共用关系是**约定**不是类型；
    有人给某一个单独换了实现，这里就该红。
    """
    registry = build_default_registry(file_root=root)
    arguments: dict[str, object] = {"path": "../escape.txt"}
    if name == "write_file":
        arguments["content"] = "x"
    elif name == "edit_file":
        arguments |= {"old_string": "a", "new_string": "b"}

    result = await _call(registry, name, **arguments)

    assert result.ok is False
    assert result.error is not None and "不在工作目录" in result.error
    assert result.data == {"path": "../escape.txt"}
    assert not (root.parent / "escape.txt").exists()


async def test_write_file_too_large_is_refused_through_the_registry(root: Path) -> None:
    """上限是在 `file_tools` 里判的,但模型看到的是 `ToolResult` —— 这条守翻译层。"""
    registry = build_default_registry(file_root=root)
    huge = "x" * (file_tools.MAX_WRITE_BYTES + 1)

    result = await _call(registry, "write_file", path="big.txt", content=huge)

    assert result.ok is False
    assert result.error is not None and "上限" in result.error
    assert not (root / "big.txt").exists()


async def test_write_file_bad_mode_is_refused_through_the_registry(root: Path) -> None:
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="a.txt", content="x", mode="append")

    assert result.ok is False
    assert result.error is not None and "mode" in result.error


async def test_write_file_missing_parent_is_refused_through_the_registry(root: Path) -> None:
    """不自动 `mkdir -p`:这是刻意的,和 `_check_parent` 的 docstring 一致。"""
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="nope/deep/a.txt", content="x")

    assert result.ok is False
    assert result.error is not None and "目录不存在" in result.error


async def test_write_tools_reject_non_string_content_through_the_registry(root: Path) -> None:
    """标量类型检查在 `_bind_arguments` 里 —— 模型传 `content: 123` 时应在
    进工具之前就被挡下,而不是在 `handle.write()` 那里抛 TypeError 变成 500。"""
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="a.txt", content=123)

    assert result.ok is False
    assert result.error is not None and "content" in result.error
    assert not (root / "a.txt").exists()


# ============================================================ 并发


async def test_concurrent_writes_to_different_files_all_land(root: Path) -> None:
    """`asyncio.to_thread` 会把写操作丢进线程池 —— 同时写多个文件不能互相踩。

    这条守的是"写工具被调用时不阻塞事件循环":如果哪天有人把 `to_thread` 去掉,
    十个并发写会串行执行,而正确性测试仍然全绿。
    """

    async def write(index: int) -> ToolResult:
        registry = build_default_registry(file_root=root)
        return await _call(registry, "write_file", path=f"f{index}.txt", content=str(index))

    results: list[ToolResult] = await asyncio.gather(*(write(i) for i in range(10)))

    assert all(item.ok for item in results)
    for index in range(10):
        assert (root / f"f{index}.txt").read_text(encoding="utf-8") == str(index)
