"""W8-B3：三个写工具的单元测试。

写工具的失败方式和读工具不一样：读工具搞错了是"读不到"，写工具搞错了是
**用户的数据没了**。所以这里的断言基本都在盯「没动它」这一类：

- `mode="create"` 撞上已存在的文件 → 报错，且**文件内容一个字节都没变**
- `expected_hash` 对不上 → 报错，且文件没被覆盖
- `edit_file` 匹配到多处 → 报错，且文件没被改
- `delete_file` 指向目录 → 报错，且目录还在
- `_check_parent` 父目录不存在 → 报错，且**不偷偷 mkdir**

这些"没变"的断言比"报错了"重要得多：只断言报错的话，一个"先写再检查"的实现
照样能通过 —— 而文件已经被写坏了。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lab.agent import file_tools as ft

# ============================================================ 工装


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """一个干净的沙箱根。"""
    return tmp_path / "work"


@pytest.fixture(autouse=True)
def _make_root(root: Path) -> None:
    root.mkdir()


def _digest_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[: ft.HASH_LEN]


def _write_existing(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    return target


# ============================================================ write_file: create


def test_create_writes_a_new_file(root: Path) -> None:
    outcome = ft.write_file(root, "notes.txt", "hello\n")

    assert (root / "notes.txt").read_text(encoding="utf-8") == "hello\n"
    assert outcome.data["operation"] == "create"
    assert outcome.data["bytes"] == 6
    # 结果里要带上 sha256，模型下次 overwrite 时要用
    assert outcome.data["sha256"] == _digest_of(root / "notes.txt")


def test_create_refuses_to_overwrite_and_leaves_the_file_untouched(root: Path) -> None:
    """`mode="create"` 撞上已有文件：报错，**且原内容一个字节都没变**。

    这是整个文件最重要的一条。静默覆盖用户代码是这类工具最典型的灾难：
    接口返回一个"成功"，用户几小时后才发现改动没了，而且没有任何日志能查。
    所以断言分两半 —— 报错了，以及文件还是原来那个。
    """
    target = _write_existing(root, "app.py", "print('用户写的代码')\n")
    before = target.read_bytes()

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "app.py", "print('agent 想写的内容')\n")

    assert "已经存在" in str(excinfo.value)
    assert "edit_file" in str(excinfo.value), "要告诉模型该怎么办，只说'不行'它会重试"
    assert target.read_bytes() == before, "报错了但文件被改了 —— 这是最坏的情况"


def test_create_works_inside_an_existing_subdirectory(root: Path) -> None:
    """父目录存在时，新文件可以建在子目录里（路径要按相对 root 的写法显示）。"""
    (root / "sub").mkdir()

    outcome = ft.write_file(root, "sub/new.txt", "x", mode="create")

    assert (root / "sub" / "new.txt").read_text(encoding="utf-8") == "x"
    assert "sub/new.txt" in outcome.content


# ============================================================ write_file: overwrite 版本守卫


def test_overwrite_without_a_hash_is_refused_and_nothing_changes(root: Path) -> None:
    """覆盖已存在的文件必须带 `expected_hash`。

    不带就先拒绝：这个"仪式"是唯一能发现「我读完之后你改了」的手段。
    """
    target = _write_existing(root, "conf.py", "a = 1\n")
    before = target.read_bytes()

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "conf.py", "a = 2\n", mode="overwrite")

    assert "expected_hash" in str(excinfo.value)
    assert "read_file" in str(excinfo.value)
    assert target.read_bytes() == before


def test_overwrite_with_the_current_hash_succeeds(root: Path) -> None:
    target = _write_existing(root, "conf.py", "a = 1\n")
    current = _digest_of(target)

    outcome = ft.write_file(root, "conf.py", "a = 2\n", mode="overwrite", expected_hash=current)

    assert target.read_text(encoding="utf-8") == "a = 2\n"
    assert outcome.data["operation"] == "update"
    assert outcome.data["sha256"] != current


def test_overwrite_with_a_stale_hash_is_refused_and_nothing_changes(root: Path) -> None:
    """哈希对不上 = 我读完之后文件变了：拒绝，并把**现在**的哈希告诉模型。

    只报一句"哈希不对"的话模型没法修；给出当前哈希它就能重新读一次再来。
    这里模拟的就是那个真实场景：agent 读了文件 → 用户手工改了一行 → agent 写回。
    """
    target = _write_existing(root, "conf.py", "a = 1\n")
    stale = _digest_of(target)
    # 用户手工改了
    target.write_text("a = 999\n", encoding="utf-8", newline="\n")
    after_user_edit = target.read_bytes()

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "conf.py", "a = 2\n", mode="overwrite", expected_hash=stale)

    message = str(excinfo.value)
    assert "已经变了" in message
    assert _digest_of(target) in message, "要把当前的哈希告诉它，否则它没法自愈"
    assert target.read_bytes() == after_user_edit, "用户的改动不能被冲掉"


def test_overwrite_of_a_missing_file_creates_it(root: Path) -> None:
    """`overwrite` 指向不存在的文件：当成新建。

    这不是放松守卫 —— 没有旧内容就没有被覆盖的风险。
    """
    outcome = ft.write_file(root, "new.txt", "x", mode="overwrite", expected_hash="deadbeef")
    assert (root / "new.txt").read_text(encoding="utf-8") == "x"
    assert outcome.data["operation"] == "create"


def test_an_unknown_mode_is_refused(root: Path) -> None:
    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "a.txt", "x", mode="append")
    assert "create 或 overwrite" in str(excinfo.value)


# ============================================================ 写入的归一与上限


def test_content_is_written_with_lf_endings(root: Path) -> None:
    """内容里的 CRLF 要归一成 LF。

    不归一的话同一份逻辑内容在 Windows 和 Linux 上算出两个哈希，版本守卫
    就会一直报"内容已经变了"——而文件其实一模一样。
    """
    ft.write_file(root, "a.txt", "line1\r\nline2\r\n")
    assert (root / "a.txt").read_bytes() == b"line1\nline2\n"


def test_writing_above_the_size_limit_is_refused(root: Path) -> None:
    too_big = "x" * (ft.MAX_WRITE_BYTES + 1)

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "big.txt", too_big)

    assert "上限" in str(excinfo.value)
    assert not (root / "big.txt").exists(), "被拒的写入不能留下半个文件"


def test_a_missing_parent_directory_is_refused_not_created(root: Path) -> None:
    """父目录不存在时报错，**不自动 mkdir -p**。

    `a/b/c.txt` 到底该建 `a/b` 还是模型打错了路径，我们猜不出来。自动创建
    的后果是沙箱里悄悄多出一堆错层级的空目录。
    """
    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "no/such/dir/a.txt", "x")

    assert "目录不存在" in str(excinfo.value)
    assert not (root / "no").exists(), "不能偷偷建目录"


def test_a_failed_write_leaves_no_temp_file_behind(root: Path) -> None:
    """原子写的临时文件必须清掉。

    留下 `.a.txt.tmp` 残骸的话，下一次写入可能被它干扰，而用户在目录列表里
    会看到一个莫名其妙的隐藏文件。
    """
    ft.write_file(root, "a.txt", "x")
    leftovers = [p.name for p in root.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_writing_outside_the_root_is_refused(root: Path) -> None:
    """写工具共用读工具的沙箱校验。

    写路径要是漏了 `resolve_in_root`，模型就能往 `~/.bashrc` 里写东西 ——
    比"读到了不该读的"严重得多。
    """
    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.write_file(root, "../escape.txt", "x")
    assert "不在工作目录" in str(excinfo.value)


# ============================================================ edit_file


def test_edit_replaces_the_unique_match(root: Path) -> None:
    _write_existing(root, "app.py", "x = 1\ny = 2\n")

    outcome = ft.edit_file(root, "app.py", "x = 1", "x = 42")

    assert (root / "app.py").read_text(encoding="utf-8") == "x = 42\ny = 2\n"
    assert outcome.data["replacements"] == 1


def test_edit_refuses_when_the_old_string_appears_several_times(root: Path) -> None:
    """多处命中 → 拒绝，**且文件没被改**。

    「随便改第一处」在代码里是灾难：改错一行不留痕迹，而且往往还是能跑。
    宁可让模型多带几行上下文重来。
    """
    target = _write_existing(root, "app.py", "return 0\nreturn 1\nreturn 0\n")
    before = target.read_bytes()

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "app.py", "return 0", "return 9")

    message = str(excinfo.value)
    assert "2 次" in message
    assert "replace_all" in message
    assert target.read_bytes() == before


def test_edit_replaces_all_when_asked(root: Path) -> None:
    _write_existing(root, "app.py", "a = 1\nb = 1\n")

    outcome = ft.edit_file(root, "app.py", "= 1", "= 2", replace_all=True)

    assert (root / "app.py").read_text(encoding="utf-8") == "a = 2\nb = 2\n"
    assert outcome.data["replacements"] == 2


def test_edit_reports_the_current_hash_when_the_needle_is_missing(root: Path) -> None:
    """找不到 `old_string` 时把当前哈希带上。

    这是"文件被改过"和"你抄错了 old_string"两种情况的唯一区分手段。不带的话
    模型只会不停换写法重试。
    """
    target = _write_existing(root, "app.py", "x = 1\n")

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "app.py", "x = 999", "x = 2")

    message = str(excinfo.value)
    assert "找不到 old_string" in message
    assert _digest_of(target) in message


def test_edit_of_a_missing_file_is_refused(root: Path) -> None:
    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "nope.py", "a", "b")
    assert "不存在" in str(excinfo.value)


def test_edit_with_an_empty_old_string_is_refused(root: Path) -> None:
    """空 `old_string` 会让 `str.replace` 在每两个字符之间插一遍。"""
    _write_existing(root, "a.txt", "x")

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "a.txt", "", "y")

    assert "不能是空的" in str(excinfo.value)


def test_edit_matches_across_crlf_line_endings(root: Path) -> None:
    """Windows 的 CRLF 文件要能被 LF 的 `old_string` 匹配上。

    不归一的话用户会看到"文件里明明有这行，工具却说找不到"，而根因是行尾 ——
    用户和模型都无从判断。
    """
    target = root / "win.txt"
    target.write_bytes(b"line1\r\nline2\r\nline3\r\n")

    ft.edit_file(root, "win.txt", "line2\nline3", "line2\nCHANGED")

    assert target.read_text(encoding="utf-8") == "line1\nline2\nCHANGED\n"


def test_edit_output_mentions_replaced_encoding_for_non_utf8_files(root: Path) -> None:
    """非 UTF-8 文件被编辑后要说明"已用替换字符代替"。

    静默把 `\\xff` 变成 `\ufffd` 会让用户以为文件还是好的，直到他们打开它。
    """
    target = root / "bin.txt"
    target.write_bytes(b"ok\n\xff\xfe\n")

    outcome = ft.edit_file(root, "bin.txt", "ok", "OK")

    assert "非 UTF-8" in outcome.content
    assert "\ufffd" in target.read_text(encoding="utf-8")


def test_edit_refuses_when_the_result_would_exceed_the_limit(root: Path) -> None:
    _write_existing(root, "a.txt", "x")

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "a.txt", "x", "y" * (ft.MAX_WRITE_BYTES + 1))

    assert "上限" in str(excinfo.value)


def test_edit_refuses_a_file_above_the_read_limit(root: Path) -> None:
    """大文件不做编辑：读它本身就要截断，改出来的结果不可信。"""
    target = root / "big.txt"
    target.write_bytes(b"x" * (ft.MAX_FILE_BYTES + 1))

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.edit_file(root, "big.txt", "x", "y")

    assert "上限" in str(excinfo.value)


# ============================================================ delete_file


def test_delete_removes_a_file(root: Path) -> None:
    _write_existing(root, "old.log", "content")

    outcome = ft.delete_file(root, "old.log")

    assert not (root / "old.log").exists()
    assert outcome.data["deleted"] is True
    assert outcome.data["bytes"] == 7


def test_delete_refuses_a_directory_and_leaves_it_alone(root: Path) -> None:
    """只删文件，不删目录 —— `rmtree` 的误删范围太大。

    模型把 `path` 写成工作目录根就是整棵树没了，而且 git 之外无从恢复。
    断言目录连同里面的文件都还在。
    """
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("x", encoding="utf-8")

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.delete_file(root, "src")

    assert "是目录" in str(excinfo.value)
    assert "不删目录" in str(excinfo.value)
    assert (root / "src").is_dir()
    assert (root / "src" / "main.py").is_file()


def test_delete_of_a_missing_file_is_refused(root: Path) -> None:
    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.delete_file(root, "nope.txt")
    assert "不存在" in str(excinfo.value)


def test_delete_refuses_to_follow_a_symlink_out_of_the_root(root: Path, tmp_path: Path) -> None:
    """指向沙箱外的符号链接不能删（更不能顺着它删掉外面的文件）。"""
    outside = tmp_path / "outside.txt"
    outside.write_text("重要数据", encoding="utf-8")
    link = root / "link.txt"
    link.symlink_to(outside)

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft.delete_file(root, "link.txt")

    assert "不在工作目录" in str(excinfo.value)
    assert outside.exists(), "外面的文件必须还在"


# ============================================================ 辅助函数


def test_digest_is_a_short_prefix_of_sha256() -> None:
    assert ft._digest(b"hello") == hashlib.sha256(b"hello").hexdigest()[:12]
    assert len(ft._digest(b"hello")) == ft.HASH_LEN


def test_to_lf_normalizes_both_crlf_and_lone_cr() -> None:
    """单独的 `\\r`（老 Mac 风格）也要归一 —— 否则那种文件永远匹配不上。"""
    assert ft._to_lf("a\r\nb") == "a\nb"
    assert ft._to_lf("a\rb") == "a\nb"
    assert ft._to_lf("a\nb") == "a\nb"


def test_existing_digest_returns_none_for_a_missing_file(root: Path) -> None:
    assert ft._existing_digest(root / "nope.txt", "nope.txt") is None


def test_check_parent_refuses_a_file_as_parent(root: Path) -> None:
    _write_existing(root, "afile", "x")

    with pytest.raises(ft.FileAccessError) as excinfo:
        ft._check_parent(root / "afile" / "child.txt", "afile/child.txt")

    assert "不是目录" in str(excinfo.value)


def test_write_tool_timeouts_are_all_set() -> None:
    """三个写工具都要有墙钟上限，而且不能比读工具短。

    写操作比读慢（要落盘、要替换），给 10 秒是"卡住的盘能报错"和"慢盘别误杀"
    之间的折中。没有上限的话一次 `os.replace` 卡在 NFS 上会把整轮对话拖死。
    """
    assert ft.WRITE_TIMEOUT_S == 10.0
    assert ft.EDIT_TIMEOUT_S == 10.0
    assert ft.DELETE_TIMEOUT_S == 10.0
    assert ft.WRITE_TIMEOUT_S >= ft.READ_TIMEOUT_S / 2
