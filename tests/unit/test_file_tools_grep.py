"""`search_content`：按内容搜文件。

这一组的重点与 `test_file_tools.py` 一致 —— 报错文案和「结果不完整时必须说出来」
比正常命中更重要。加了 grep 之后模型最可能的误用是：

1. 把正则当普通文本（`(aaa)` 直接崩）；
2. 在一个巨大的目录上搜，拿到截断结果却当成全部，然后告诉用户「仓库里没有」；
3. 拿 `search_files` 找内容，反复失败还不换工具。

所以下面的用例里，「截断要说出来」「跳过要记账」「教模型转义」三类各占一批。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab.agent import deadline, file_tools
from lab.agent.file_tools import FileAccessError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """一个典型工作目录：源码、文档、噪音目录、二进制、超大文件各一份。"""
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "node_modules" / "pkg").mkdir(parents=True)
    (work / "notes.md").write_text("# 笔记\n这里有一项 TODO\n干净的一行\n", encoding="utf-8")
    (work / "src" / "app.py").write_text(
        "import os\n\n\ndef handler(x):\n    # TODO: 补测试\n    return x + 1\n",
        encoding="utf-8",
    )
    (work / "src" / "util.py").write_text("def helper():\n    return 42\n", encoding="utf-8")
    (work / "node_modules" / "pkg" / "index.js").write_text("// TODO vendor\n", encoding="utf-8")
    (work / "blob.bin").write_bytes(b"TODO\x00\x01\x02\x03binary")
    return work


# ------------------------------------------------------------------ 正常命中


def test_finds_text_across_files(root: Path) -> None:
    outcome = file_tools.search_content(root, "TODO")
    assert "notes.md" in outcome.content
    assert "src/app.py" in outcome.content
    assert "2: 这里有一项 TODO" in outcome.content
    assert outcome.data["count"] == 2
    # 可搜的是 notes.md / src/app.py / src/util.py；node_modules 被剪、blob.bin 是二进制。
    assert outcome.data["files"] == 3


def test_noise_directories_are_pruned(root: Path) -> None:
    """`node_modules` 里的 TODO 不能出现 —— 剪枝比过滤值钱，它省的是枚举时间。"""
    outcome = file_tools.search_content(root, "TODO")
    assert "node_modules" not in outcome.content
    assert "vendor" not in outcome.content


def test_binary_files_are_skipped_and_counted(root: Path) -> None:
    outcome = file_tools.search_content(root, "TODO")
    assert "blob.bin" not in outcome.content
    assert outcome.data["skipped_binary"] == 1
    assert "跳过 1 个二进制文件" in outcome.content


def test_gbk_style_non_utf8_is_still_searched(root: Path) -> None:
    """非 UTF-8 但确实是文本的文件必须照搜 —— 跳过它等于「搜不到还不说」。

    `blob.bin` 靠 NUL 判定为二进制；这里这个文件用 GBK 编码但没有 NUL，
    它应该被当文本读进来（无效字节替换成 U+FFFD），而不是被静默跳过。
    """
    (root / "legacy.txt").write_bytes("中文TODO内容\n".encode("gbk"))
    outcome = file_tools.search_content(root, "TODO")
    assert "legacy.txt" in outcome.content
    assert outcome.data["skipped_binary"] == 1  # 只有 blob.bin


def test_regex_pattern_works(root: Path) -> None:
    outcome = file_tools.search_content(root, r"def \w+\(")
    assert "src/app.py" in outcome.content
    assert "src/util.py" in outcome.content


def test_glob_filter_narrows_the_search(root: Path) -> None:
    outcome = file_tools.search_content(root, "TODO", glob="*.py")
    assert "notes.md" not in outcome.content
    assert "src/app.py" in outcome.content


def test_path_limits_the_subtree(root: Path) -> None:
    outcome = file_tools.search_content(root, "TODO", path="src")
    assert outcome.data["root"] == "src"
    assert "notes.md" not in outcome.content
    assert "src/app.py" in outcome.content


def test_line_numbers_are_one_based(root: Path) -> None:
    outcome = file_tools.search_content(root, "def handler")
    assert "4: def handler(x):" in outcome.content


def test_results_are_grouped_by_file(root: Path) -> None:
    """同一个文件的命中挨在一起，且文件路径单独占一行。

    为什么不是 `path:line: text`：路径里本来就可以有冒号，模型切不回去，
    接下来那次 `read_file` 就必然失败。
    """
    lines = file_tools.search_content(root, "TODO").content.splitlines()
    header = lines[0]
    assert header.startswith("匹配 2 处，分布在 2 个文件")
    # 文件路径行没有缩进，命中行缩进两格。
    path_lines = [line for line in lines[1:] if line and not line.startswith("  ")]
    assert "notes.md" in path_lines
    assert "src/app.py" in path_lines


def test_long_lines_are_clipped_from_the_right(root: Path) -> None:
    (root / "wide.txt").write_text("x" * 500 + "NEEDLE\n", encoding="utf-8")
    outcome = file_tools.search_content(root, "NEEDLE")
    hit = next(
        line for line in outcome.content.splitlines() if "NEEDLE" not in line and "xxx" in line
    )
    assert hit.endswith("…")
    assert len(hit.strip()) == file_tools.MAX_GREP_LINE_CHARS + 1 + len("1: ")


def test_leading_whitespace_is_kept(root: Path) -> None:
    """只去行尾空白。行首缩进有信息（看得出在哪个块里）。"""
    (root / "indented.py").write_text("        TARGET = 1\n", encoding="utf-8")
    outcome = file_tools.search_content(root, "TARGET")
    assert "  1:         TARGET = 1" in outcome.content


# --------------------------------------------------- 结果不完整必须说出来


def test_truncation_is_reported_in_the_body(root: Path) -> None:
    (root / "many.txt").write_text("\n".join(["HIT"] * 20), encoding="utf-8")
    outcome = file_tools.search_content(root, "HIT", max_results=3)
    assert outcome.data["truncated"] is True
    assert outcome.data["count"] == 3
    assert "只返回了前 3 处" in outcome.content
    assert "匹配 3 处" in outcome.content


def test_max_results_has_an_absolute_ceiling(root: Path) -> None:
    """模型传 `max_results=10**9` 不能真的返回十亿条。"""
    (root / "many.txt").write_text("\n".join(["HIT"] * 20), encoding="utf-8")
    outcome = file_tools.search_content(root, "HIT", max_results=10**9)
    assert outcome.data["count"] == 20
    assert outcome.data["truncated"] is False


def test_zero_max_results_still_returns_one(root: Path) -> None:
    """模型偶尔传 0。返回 0 条是最差的选择 —— 它会以为「没有」。"""
    outcome = file_tools.search_content(root, "TODO", max_results=0)
    assert outcome.data["count"] == 1


def test_no_match_says_how_many_files_were_scanned(root: Path) -> None:
    """「搜了 4 个文件没有匹配」和「没搜就返回空」必须能区分开。"""
    outcome = file_tools.search_content(root, "绝对不存在的词zzz")
    assert "搜了 3 个文本文件" in outcome.content
    assert "没有匹配" in outcome.content
    assert outcome.data["count"] == 0


def test_oversized_files_are_skipped_before_reading(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先看 `stat().st_size` 再决定读不读：5 MB 以上的文件连打开都不必。"""
    monkeypatch.setattr(file_tools, "MAX_GREP_FILE_BYTES", 64)
    (root / "huge.txt").write_text("x" * 200 + "NEEDLE\n", encoding="utf-8")
    outcome = file_tools.search_content(root, "NEEDLE")
    # 上限压到 64 字节后，fixture 里别的文件也可能超限，所以只断言「跳过了」。
    assert outcome.data["skipped_large"] >= 1
    assert "huge.txt" not in outcome.content
    assert "超过" in outcome.content


def test_deadline_stops_the_walk_and_says_so(root: Path) -> None:
    """到截止时刻要停，而且必须写在正文里。

    不写的后果：模型拿到「搜了 3 个文件没有匹配」会得出「仓库里没有」，
    而实际它只搜了 3 个 —— 一个会被用户当成事实的错误答案。
    """
    with deadline.arm(0.0):
        outcome = file_tools.search_content(root, "TODO")
    assert outcome.data["timed_out"] is True
    assert "到时间上限就停了" in outcome.content
    assert outcome.data["count"] == 0


# ------------------------------------------------------------------ 报错文案


def test_empty_pattern_is_rejected_with_an_example(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "   ")
    assert "pattern 不能是空的" in str(excinfo.value)
    assert "例如 TODO" in str(excinfo.value)


def test_null_byte_in_pattern_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "a\x00b")
    assert "空字节" in str(excinfo.value)


def test_broken_regex_teaches_escaping(root: Path) -> None:
    """`re.error` 原文模型不一定能联想出「你想搜的是普通文本」。"""
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "(未闭合")
    message = str(excinfo.value)
    assert "正则写错了" in message
    assert "记得转义" in message
    assert ". * + ?" in message


def test_glob_cannot_escape_the_root(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "x", glob="../../*.md")
    assert "不能用 .." in str(excinfo.value)


def test_path_cannot_escape_the_root(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "x", path="../..")
    assert "不在工作目录" in str(excinfo.value)


def test_a_file_as_path_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_content(root, "x", path="notes.md")
    assert "不是目录" in str(excinfo.value)


def test_missing_directory_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError):
        file_tools.search_content(root, "x", path="no_such_dir")


# ------------------------------------------------------------------ 边界与结构


def test_symlink_pointing_outside_is_not_followed(root: Path, tmp_path: Path) -> None:
    """工作目录里放一个指向外面的软链，不能读它的内容。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET_TOKEN\n", encoding="utf-8")
    link = root / "leak.txt"
    try:
        link.symlink_to(secret)
    except OSError:  # pragma: no cover - 无权限建链接时跳过
        pytest.skip("这台机器建不了符号链接")
    outcome = file_tools.search_content(root, "SECRET_TOKEN")
    assert "leak.txt" not in outcome.content
    assert outcome.data["count"] == 0


def test_symlink_pointing_inside_is_followed(root: Path) -> None:
    """防过度防御：指向 root 内部的链接必须能被搜到。"""
    link = root / "alias.md"
    try:
        link.symlink_to(root / "notes.md")
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")
    outcome = file_tools.search_content(root, "TODO")
    assert "alias.md" in outcome.content


def test_a_symlinked_directory_is_not_walked_into(root: Path, tmp_path: Path) -> None:
    """`followlinks=False`：根上放一个指向 `/` 的软链不能把整个文件系统搜一遍。"""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "far.txt").write_text("FARAWAY\n", encoding="utf-8")
    link = root / "escape"
    try:
        link.symlink_to(tmp_path / "outside", target_is_directory=True)
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")
    outcome = file_tools.search_content(root, "FARAWAY")
    assert outcome.data["count"] == 0


def test_empty_directory_reports_zero_scanned(root: Path) -> None:
    (root / "empty").mkdir()
    outcome = file_tools.search_content(root, "anything", path="empty")
    assert outcome.data["files"] == 0
    assert "搜了 0 个文本文件" in outcome.content


def test_data_carries_every_counter(root: Path) -> None:
    """`data` 的键是契约：UI 和复盘脚本按它取数，改名要一起改。"""
    outcome = file_tools.search_content(root, "TODO")
    assert set(outcome.data) == {
        "pattern",
        "root",
        "count",
        "files",
        "truncated",
        "timed_out",
        "skipped_binary",
        "skipped_large",
    }


def test_pattern_is_echoed_back_normalised(root: Path) -> None:
    """pattern 去掉首尾空白后回显，模型能确认自己搜的是什么。"""
    outcome = file_tools.search_content(root, "  TODO  ")
    assert outcome.data["pattern"] == "TODO"
    assert "pattern=TODO" in outcome.content
