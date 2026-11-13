"""W8-B2：三个内置文件工具的沙箱与 IO。

这一组里最重要的不是「能读到文件」，而是**读不到的时候报什么**。所以沙箱用例
比正常路径的用例多：`../` 逃逸、绝对路径逃逸、指向外面的符号链接、设备文件、
超大文件、非 UTF-8、越界 depth —— 每一条都对应一个「如果不拦会怎样」。

用真文件系统（tmp_path）而不是 mock：路径解析这件事的正确性完全取决于
`resolve()` 与真实目录结构的关系，mock 出来只是在测自己的假设。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lab.agent import file_tools
from lab.agent.file_tools import FileAccessError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """一个干净的工作目录，里面有子目录与几个文件。"""
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (work / "notes.md").write_text("# 笔记\n第一行\n", encoding="utf-8")
    (work / "docs" / "guide.md").write_text("指南正文\n第二行\n第三行\n", encoding="utf-8")
    (work / "docs" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    return work


# ------------------------------------------------------------------ 正常路径


def test_list_directory_shows_files_and_dirs(root: Path) -> None:
    outcome = file_tools.list_directory(root)
    assert "[DIR] docs/" in outcome.content
    assert "[FILE]" in outcome.content
    assert "notes.md" in outcome.content
    assert outcome.data["entries"] >= 2


def test_list_directory_relative_and_absolute_agree(root: Path) -> None:
    """模型经常把刚列出来的绝对路径塞回来，两种写法都得能用。"""
    relative = file_tools.list_directory(root, "docs")
    absolute = file_tools.list_directory(root, str((root / "docs").resolve()))
    assert relative.content == absolute.content


def test_list_directory_default_is_the_root(root: Path) -> None:
    assert file_tools.list_directory(root).data["path"] == "."


def test_read_file_numbers_the_lines(root: Path) -> None:
    outcome = file_tools.read_file(root, "notes.md")
    assert outcome.content.splitlines()[0] == "1\t# 笔记"
    assert outcome.content.splitlines()[1] == "2\t第一行"
    assert outcome.data["total_lines"] == 2


def test_read_file_pages_with_offset_and_limit(root: Path, tmp_path: Path) -> None:
    """读第 100-110 行要真的是那几行 —— 这是文档 6.2 点名的验收项。"""
    big = tmp_path / "work" / "big.txt"
    big.write_text("\n".join(f"line-{i}" for i in range(1, 301)) + "\n", encoding="utf-8")

    outcome = file_tools.read_file(root, "big.txt", offset=100, limit=11)
    # 正文里除编号行之外还会追加「还有 N 行未显示」的说明，所以按 `数字\t` 过滤。
    numbered = [line for line in outcome.content.splitlines() if line[:1].isdigit()]
    assert len(numbered) == 11
    assert numbered[0] == "100\tline-100"
    assert numbered[10] == "110\tline-110"
    assert outcome.data["remaining_lines"] == 300 - 110


def test_read_file_says_how_many_lines_are_left(root: Path, tmp_path: Path) -> None:
    big = tmp_path / "work" / "big.txt"
    big.write_text("\n".join("x" for _ in range(50)), encoding="utf-8")
    outcome = file_tools.read_file(root, "big.txt", limit=10)
    assert "还有 40 行未显示" in outcome.content
    assert "offset=11" in outcome.content


def test_read_file_caps_limit(root: Path, tmp_path: Path) -> None:
    """`limit` 传得再大也只读上限那么多行。"""
    big = tmp_path / "work" / "big.txt"
    big.write_text("\n".join("x" for _ in range(file_tools.MAX_READ_LINES + 500)), encoding="utf-8")
    outcome = file_tools.read_file(root, "big.txt", limit=10_000_000)
    assert outcome.data["returned_lines"] == file_tools.MAX_READ_LINES


def test_search_files_glob_matches(root: Path) -> None:
    outcome = file_tools.search_files(root, "**/*.md")
    assert "notes.md" in outcome.content
    assert "docs/guide.md" in outcome.content
    assert outcome.data["count"] == 2


def test_search_files_reports_no_match_without_error(root: Path) -> None:
    outcome = file_tools.search_files(root, "**/*.nope")
    assert "没有匹配" in outcome.content
    assert outcome.data["count"] == 0


def test_search_files_can_be_scoped_with_root(root: Path) -> None:
    outcome = file_tools.search_files(root, "*.md", path="docs")
    assert "docs/guide.md" in outcome.content
    assert "notes.md" not in outcome.content


def test_search_files_ignores_noise_directories(root: Path) -> None:
    noise = root / "node_modules" / "pkg"
    noise.mkdir(parents=True)
    (noise / "readme.md").write_text("x", encoding="utf-8")
    outcome = file_tools.search_files(root, "**/*.md")
    assert "node_modules" not in outcome.content


def test_list_directory_skips_noise_directories(root: Path) -> None:
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
    assert "__pycache__" not in file_tools.list_directory(root).content


# ------------------------------------------------------------------ 沙箱：越界


def test_parent_escape_is_rejected(root: Path) -> None:
    """`../../etc/passwd` 是文档点名的第一条验收项。"""
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "../../etc/passwd")
    assert "不在工作目录" in str(excinfo.value)


def test_absolute_path_outside_root_is_rejected(root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, str(outside))
    assert "不在工作目录" in str(excinfo.value)


def test_traversal_that_stays_inside_is_allowed(root: Path) -> None:
    """防过度防御：`docs/../notes.md` 解析后仍在 root 内，必须能读。"""
    outcome = file_tools.read_file(root, "docs/../notes.md")
    assert "笔记" in outcome.content


def test_search_pattern_cannot_escape(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_files(root, "../../**/*.py")
    assert "不能用 .." in str(excinfo.value)


def test_search_pattern_cannot_be_absolute(root: Path) -> None:
    with pytest.raises(FileAccessError):
        file_tools.search_files(root, "/etc/**/*.conf")


def test_search_pattern_cannot_be_empty(root: Path) -> None:
    with pytest.raises(FileAccessError):
        file_tools.search_files(root, "   ")


def test_symlink_pointing_outside_is_rejected(root: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    link = root / "leak.txt"
    try:
        link.symlink_to(secret)
    except OSError:  # pragma: no cover - Windows 无权限时跳过
        pytest.skip("这台机器建不了符号链接")
    with pytest.raises(FileAccessError):
        file_tools.read_file(root, "leak.txt")


def test_symlink_pointing_inside_is_allowed(root: Path) -> None:
    """防过度防御：指向 root 内部的链接必须能用，这是正常工作流。"""
    link = root / "alias.md"
    try:
        link.symlink_to(root / "notes.md")
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")
    assert "笔记" in file_tools.read_file(root, "alias.md").content


def test_list_directory_marks_outward_symlink(root: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = root / "elsewhere"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")
    assert "指向工作目录之外" in file_tools.list_directory(root).content


def test_null_byte_in_path_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "a\x00b")
    assert "空字节" in str(excinfo.value)


def test_sibling_directory_with_the_same_prefix_is_not_inside(root: Path, tmp_path: Path) -> None:
    """`/work2` 不是 `/work` 的子目录 —— `startswith` 写法会在这里放行。"""
    sibling = tmp_path / "work2"
    sibling.mkdir()
    (sibling / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileAccessError):
        file_tools.read_file(root, str(sibling / "x.txt"))


def test_dot_dot_in_the_middle_resolves_before_checking(root: Path) -> None:
    """字面前缀是 root，解析后在外面 —— 必须拒绝。"""
    with pytest.raises(FileAccessError):
        file_tools.read_file(root, "docs/../../outside.txt")


# ------------------------------------------------------------------ 沙箱：文件类型


def test_directory_cannot_be_read_as_a_file(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "docs")
    assert "不是普通文件" in str(excinfo.value)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="需要 mkfifo")
def test_fifo_cannot_be_read(root: Path) -> None:
    """读管道会一直阻塞到超时 —— 表现出来是「服务卡住」，最难查。"""
    fifo = root / "pipe"
    try:
        os.mkfifo(fifo)
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了 fifo")
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "pipe")
    assert "不是普通文件" in str(excinfo.value)


def test_list_directory_on_a_file_says_to_use_read_file(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.list_directory(root, "notes.md")
    assert "read_file" in str(excinfo.value)


# ------------------------------------------------------------------ 大小与编码


def test_oversized_file_is_rejected_with_a_way_forward(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不截断返回：截断后模型会以为「文件就到这儿」，据此给出错误结论。"""
    monkeypatch.setattr(file_tools, "MAX_FILE_BYTES", 16)
    big = root / "big.txt"
    big.write_text("x" * 100, encoding="utf-8")
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "big.txt")
    message = str(excinfo.value)
    assert "超过单次读取上限" in message
    assert "search_files" in message


def test_non_utf8_bytes_are_replaced_and_flagged(root: Path) -> None:
    target = root / "gbk.txt"
    target.write_bytes("中文".encode("gbk"))
    outcome = file_tools.read_file(root, "gbk.txt")
    assert outcome.data["encoding_replaced"] is True
    assert "非 UTF-8" in outcome.content
    assert "\ufffd" in outcome.content


def test_valid_utf8_is_not_flagged(root: Path) -> None:
    assert file_tools.read_file(root, "notes.md").data["encoding_replaced"] is False


def test_offset_past_the_end_says_so(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "notes.md", offset=99)
    assert "只有 2 行" in str(excinfo.value)


def test_offset_below_one_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "notes.md", offset=0)
    assert "从 1 开始" in str(excinfo.value)


def test_limit_below_one_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError):
        file_tools.read_file(root, "notes.md", limit=0)


def test_missing_file_reports_not_found(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "nope.txt")
    assert "文件不存在" in str(excinfo.value)


# ------------------------------------------------------------------ 深度与条目上限


def test_depth_limits_the_tree(root: Path, tmp_path: Path) -> None:
    """5 层深目录，`depth=2` 只出两层 —— 文档 6.2 点名的验收项。"""
    current = root
    for level in range(1, 6):
        current = current / f"l{level}"
        current.mkdir()
        (current / f"f{level}.txt").write_text("x", encoding="utf-8")

    # depth=2 表示「列两层」：root 的直接子项是第 1 层，l1 的内容是第 2 层。
    # 所以 f1.txt（在第 2 层）出现、f2.txt（在第 3 层）不出现。
    shallow = file_tools.list_directory(root, ".", depth=2)

    assert "[DIR] l1/" in shallow.content
    assert "f1.txt" in shallow.content
    assert "f2.txt" not in shallow.content

    # 五层深再用 depth=5 能到底（l5 本身是第 5 层）。但 f5.txt 在它里面、属第 6 层，
    # 超过 `MAX_LIST_DEPTH` 就看不到了 —— 这是硬上限，想看更深的要用 path 下去。
    deep = file_tools.list_directory(root, ".", depth=5)
    assert "l5/" in deep.content
    assert "f4.txt" in deep.content
    assert "f5.txt" not in deep.content
    assert deep.data["depth"] == 5

    # 用 path 指定子目录就能继续往深处看。
    nested = file_tools.list_directory(root, "l1/l2/l3/l4", depth=2)
    assert "f5.txt" in nested.content


def test_depth_is_capped(root: Path) -> None:
    assert file_tools.list_directory(root, ".", depth=99).data["depth"] == file_tools.MAX_LIST_DEPTH


def test_depth_below_one_falls_back_to_one(root: Path) -> None:
    assert file_tools.list_directory(root, ".", depth=0).data["depth"] == 1


def test_entry_cap_is_reported(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_tools, "MAX_LIST_ENTRIES", 3)
    for index in range(10):
        (root / f"f{index}.txt").write_text("x", encoding="utf-8")

    outcome = file_tools.list_directory(root)
    assert outcome.data["truncated"] is True
    assert "只列了前 3 个条目" in outcome.content


def test_search_result_cap_is_reported(root: Path) -> None:
    for index in range(5):
        (root / f"x{index}.md").write_text("x", encoding="utf-8")

    outcome = file_tools.search_files(root, "*.md", max_results=2)
    assert outcome.data["truncated"] is True
    assert "只返回了前 2 个" in outcome.content


def test_search_result_cap_has_an_absolute_ceiling(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_tools, "MAX_SEARCH_RESULTS", 3)
    for index in range(10):
        (root / f"x{index}.md").write_text("x", encoding="utf-8")
    outcome = file_tools.search_files(root, "*.md", max_results=999)
    assert outcome.data["count"] == 3


def test_search_on_missing_directory_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_files(root, "*.md", path="nope")
    assert "不是目录" in str(excinfo.value)


# ------------------------------------------------------------------ 辅助函数


def test_human_size_switches_units() -> None:
    assert file_tools._human_size(512) == "512 B"
    assert file_tools._human_size(2048) == "2.0 KB"
    assert file_tools._human_size(5 * 1024 * 1024) == "5.0 MB"


def test_relative_display_uses_forward_slashes(root: Path) -> None:
    nested = root / "docs" / "guide.md"
    assert file_tools._relative_display(nested, root) == "docs/guide.md"


def test_resolve_in_root_defaults_to_the_root(root: Path) -> None:
    assert file_tools.resolve_in_root(root, "") == root.resolve()
    assert file_tools.resolve_in_root(root, "   ") == root.resolve()
