"""W8-B2：三个文件工具在注册表里「该出现时出现、不该出现时消失」。

为什么不写在 `test_file_tools.py` 里：那里测的是文件系统语义（能读什么、不能读什么），
这里测的是**装配**——`file_root` 为 `None` 时注册表里根本没有这三个工具。
装配错了的症状是「设置页明明保存了，模型还是说没有权限」，而文件工具本身的测试
全绿都发现不了。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lab.agent import file_tools
from lab.agent.tools import ToolRegistry, build_default_registry


def _names(registry: ToolRegistry) -> set[str]:
    return set(registry.names())


def test_no_file_tools_without_a_root() -> None:
    """没配工作目录时三个工具都不在 —— 用户不会看到三个永远报错的工具。"""
    names = _names(build_default_registry())
    assert "list_directory" not in names
    assert "read_file" not in names
    assert "search_files" not in names


def test_file_tools_appear_once_a_root_is_given(tmp_path: Path) -> None:
    names = _names(build_default_registry(file_root=tmp_path))
    assert {"list_directory", "read_file", "search_files"} <= names


def test_file_tools_are_read_kind(tmp_path: Path) -> None:
    """三个都是只读。写成 write 会让 B3 的审批拦住每一次列目录。"""
    registry = build_default_registry(file_root=tmp_path)
    for name in ("list_directory", "read_file", "search_files"):
        assert registry.kinds()[name] == "read"


def test_file_tools_declare_their_timeouts(tmp_path: Path) -> None:
    """遍历会卡住，所以每个都自带预算，不靠循环的 30 秒默认值。"""
    registry = build_default_registry(file_root=tmp_path)
    assert registry.timeout_for("list_directory", 30.0) == file_tools.LIST_TIMEOUT_S
    assert registry.timeout_for("read_file", 30.0) == file_tools.READ_TIMEOUT_S
    assert registry.timeout_for("search_files", 30.0) == file_tools.SEARCH_TIMEOUT_S


def test_schema_is_generated_from_the_signature(tmp_path: Path) -> None:
    """`offset`/`limit` 这类可选参数必须带默认值，否则模型每次都得自己填。"""
    registry = build_default_registry(file_root=tmp_path)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "read_file")
    params = spec["function"]["parameters"]
    assert params["required"] == ["path"]
    assert set(params["properties"]) == {"path", "offset", "limit"}


def test_description_names_the_working_directory(tmp_path: Path) -> None:
    """工具描述里必须写出沙箱根：模型据此才知道「目录外不能碰」。

    不写的话，模型会去试 `/etc/passwd`，拿到拒绝之后再向用户解释一个
    它一开始就该知道的事实 —— 多花一轮，而且用户看到的是「我先试了一下」。
    """
    registry = build_default_registry(file_root=tmp_path)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "read_file")
    description = spec["function"]["description"]
    assert str(tmp_path) in description
    assert "只能访问这个工作目录内的文件" in description


# ------------------------------------------------------------------ 真的调用


def _call(registry: ToolRegistry, name: str, arguments: dict[str, Any]) -> Any:
    return asyncio.run(registry.invoke(name, json.dumps(arguments)))


def test_read_file_tool_reads_real_content(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("第一行\n第二行\n", encoding="utf-8")
    result = _call(build_default_registry(file_root=tmp_path), "read_file", {"path": "a.txt"})
    assert result.ok is True
    assert "1\t第一行" in result.content
    assert result.data is not None
    assert result.data["total_lines"] == 2


def test_list_directory_tool_works(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    result = _call(build_default_registry(file_root=tmp_path), "list_directory", {})
    assert result.ok is True
    assert "a.txt" in result.content


def test_search_files_tool_works(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    result = _call(
        build_default_registry(file_root=tmp_path), "search_files", {"pattern": "**/*.md"}
    )
    assert result.ok is True
    assert "a.md" in result.content


def test_escape_returns_a_failed_result_not_an_exception(tmp_path: Path) -> None:
    """越界必须变成 `ToolResult(ok=False)`，**不能抛异常**。

    抛异常的话 `invoke()` 会兜成一条笼统的「工具执行出错」，模型看不到
    「路径在工作目录之外」这句话，就会换个参数再试一次 —— 越试越远。
    """
    result = _call(
        build_default_registry(file_root=tmp_path), "read_file", {"path": "../../etc/passwd"}
    )
    assert result.ok is False
    assert result.error is not None
    assert "不在工作目录" in result.error
    assert result.data == {"path": "../../etc/passwd"}


def test_missing_file_returns_a_failed_result(tmp_path: Path) -> None:
    result = _call(build_default_registry(file_root=tmp_path), "read_file", {"path": "nope.txt"})
    assert result.ok is False
    assert result.error is not None
    assert "文件不存在" in result.error


def test_vanished_root_still_registers_the_tools(tmp_path: Path) -> None:
    """目录配过又没了：工具仍然在，调用时给出可操作的错误。

    如果这时工具「消失」，用户看到的症状和「从来没配过」一模一样，
    而模型会开始自由发挥（自己编文件内容），那比报错糟得多。
    """
    gone = tmp_path / "gone"
    registry = build_default_registry(file_root=gone)
    assert "read_file" in _names(registry)

    result = _call(registry, "list_directory", {})
    assert result.ok is False
    assert result.error is not None


def test_file_tools_and_mcp_tools_coexist(tmp_path: Path) -> None:
    """MCP 工具与内置文件工具同时在场时，两边的名字都必须还在。"""
    from lab.agent.tools import ToolSpec

    async def _noop() -> Any:  # pragma: no cover - 不会被调用
        raise AssertionError("不该被调用")

    mcp_spec = ToolSpec(
        name="mcp__fs__read_text_file",
        description="来自 MCP 服务器",
        parameters={"type": "object", "properties": {}},
        kind="read",
        handler=_noop,
    )
    registry = build_default_registry(file_root=tmp_path, mcp_tools=[mcp_spec])
    names = _names(registry)
    assert "read_file" in names
    assert "mcp__fs__read_text_file" in names


@pytest.mark.parametrize("name", ["list_directory", "read_file", "search_files"])
def test_every_file_tool_is_documented_for_the_model(tmp_path: Path, name: str) -> None:
    """description 必须够长、且写上「目录之外会返回错误」这句边界。

    W7 的 `probe-desc-ab.py` 实证过：写清「什么时候不该用」比多写「能做什么」
    更能减少误调用，所以这条不是凑字数的断言。
    """
    registry = build_default_registry(file_root=tmp_path)
    spec = next(item for item in registry.specs() if item["function"]["name"] == name)
    description = spec["function"]["description"]
    assert len(description) > 60
    assert "工作目录" in description


# ------------------------------------------------------- B1：search_content


def test_search_content_is_not_registered_without_a_root() -> None:
    """没配工作目录时它也不能在 —— 和另外三个读工具一个规矩。"""
    assert "search_content" not in _names(build_default_registry())


def test_search_content_appears_with_a_root(tmp_path: Path) -> None:
    names = _names(build_default_registry(file_root=tmp_path))
    assert "search_content" in names


def test_search_content_is_read_kind(tmp_path: Path) -> None:
    """搜内容是只读：写成 write 会让每一次 grep 都要用户点一次同意。"""
    registry = build_default_registry(file_root=tmp_path)
    assert registry.kinds()["search_content"] == "read"


def test_search_content_declares_its_timeout(tmp_path: Path) -> None:
    """遍历会卡住，所以它自带预算，不靠循环的 30 秒默认值。"""
    registry = build_default_registry(file_root=tmp_path)
    assert registry.timeout_for("search_content", 30.0) == file_tools.GREP_TIMEOUT_S


def test_search_content_schema_is_generated_from_the_signature(tmp_path: Path) -> None:
    """只有 `pattern` 是必需的；另外三个都带默认值，否则模型每次都得自己猜。"""
    registry = build_default_registry(file_root=tmp_path)
    spec = next(item for item in registry.specs() if item["function"]["name"] == "search_content")
    params = spec["function"]["parameters"]
    assert params["required"] == ["pattern"]
    assert set(params["properties"]) == {"pattern", "path", "glob", "max_results"}
    assert params["properties"]["max_results"]["type"] == "integer"
    assert params["properties"]["max_results"]["default"] == file_tools.DEFAULT_GREP_RESULTS


def test_search_content_description_points_away_from_search_files(tmp_path: Path) -> None:
    """两个工具名字太像，描述里必须写清「谁搜名字、谁搜内容」。

    这是模型在工具列表里唯一能看到的东西 —— 写不清楚，它就会拿
    `search_files` 找内容然后反复失败。
    """
    registry = build_default_registry(file_root=tmp_path)
    specs = {item["function"]["name"]: item["function"] for item in registry.specs()}
    content_description = specs["search_content"]["description"]
    files_description = specs["search_files"]["description"]
    assert "search_content" in files_description
    assert "只匹配**文件名**" in files_description
    assert "用 search_content" in files_description
    assert str(tmp_path) in content_description
    assert "只能搜这个工作目录内的文件" in content_description


def test_search_content_tool_end_to_end(tmp_path: Path) -> None:
    """真调一次：模型看到的就是这一份正文。"""
    (tmp_path / "app.py").write_text(
        "import os\n\ndef handler(x):\n    return x\n", encoding="utf-8"
    )
    registry = build_default_registry(file_root=tmp_path)
    result = _call(registry, "search_content", {"pattern": "def \\w+\\("})
    assert result.ok is True
    assert "app.py" in result.content
    assert "3: def handler(x):" in result.content


def test_search_content_tool_reports_a_bad_regex_as_a_result(tmp_path: Path) -> None:
    """坏正则是 `ok=False`，不是异常 —— 模型能读到原因并自己改。"""
    registry = build_default_registry(file_root=tmp_path)
    result = _call(registry, "search_content", {"pattern": "(未闭合"})
    assert result.ok is False
    assert result.error is not None and "正则写错了" in result.error
    assert result.to_tool_message().startswith("ToolError:")


def test_search_content_tool_refuses_paths_outside_the_root(tmp_path: Path) -> None:
    registry = build_default_registry(file_root=tmp_path)
    result = _call(registry, "search_content", {"pattern": "x", "path": "../.."})
    assert result.ok is False
    assert result.error is not None and "不在工作目录" in result.error
