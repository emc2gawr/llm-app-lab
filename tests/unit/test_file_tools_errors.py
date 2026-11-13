"""补 file_tools.py 剩余未覆盖分支的测试（覆盖率 89% → 接近 100%）。

这些分支都是「系统层出错」的路径，正常流程走不到，所以要显式 monkeypatch：
它们恰恰是用户真遇到问题时唯一会看到的文案，不能就这么放着不测。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab.agent import file_tools
from lab.agent.file_tools import FileAccessError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (work / "notes.md").write_text("# 笔记\n", encoding="utf-8")
    (work / "docs" / "guide.md").write_text("正文\n", encoding="utf-8")
    return work


# ------------------------------------------------------------- resolve 抛错


def test_unresolvable_path_reports_the_reason(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """符号链接成环时 `resolve()` 抛 OSError（ELOOP），要转成人话。

    只让**目标**的 `resolve()` 抛：`resolve_in_root()` 开头还要用
    `root.resolve()` 算沙箱根，把整个函数换掉的话异常会从别处冒出来。
    """
    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "loop":
            raise OSError("ELOOP: 符号链接层级过多")
        return real_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.resolve_in_root(root, "loop")
    assert "路径无法解析" in str(excinfo.value)


# ------------------------------------------------------------- stat 抛错


def test_stat_failure_outside_not_found_is_explained(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """权限不足（EACCES）不是「不存在」，文案要能区分。"""

    def boom(self: Path, **_kwargs: object) -> object:
        raise PermissionError("EACCES")

    monkeypatch.setattr(Path, "stat", boom)
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "notes.md")
    assert "读不了" in str(excinfo.value)
    assert "PermissionError" in str(excinfo.value)


def test_open_failure_is_explained(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`os.open` 失败（例如被 O_NOFOLLOW 挡下的符号链接）。"""

    def boom(*_args: object, **_kwargs: object) -> int:
        raise OSError("ELOOP: 不允许跟随符号链接")

    monkeypatch.setattr(file_tools.os, "open", boom)
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "notes.md")
    assert "打不开" in str(excinfo.value)


def test_read_failure_after_open_is_explained(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """打开成功、读到一半 IO 出错（坏盘、拔掉的移动硬盘）。"""

    real_fdopen = file_tools.os.fdopen

    class _BrokenHandle:
        def __enter__(self) -> _BrokenHandle:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, _size: int = -1) -> bytes:
            raise OSError("EIO: 输入/输出错误")

    def fake_fdopen(fd: int, *_args: object, **_kwargs: object) -> object:
        real_fdopen(fd, "rb").close()
        return _BrokenHandle()

    monkeypatch.setattr(file_tools.os, "fdopen", fake_fdopen)
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.read_file(root, "notes.md")
    assert "读" in str(excinfo.value) and "时出错" in str(excinfo.value)


# ------------------------------------------------------------- 列目录时的异常


def test_unreadable_subdirectory_is_marked_in_the_listing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """子目录读不了：跳过它并留一行说明，不要整个列表失败。

    用户要的是「这个目录里有什么」，一个子目录读不了不该让整件事白做。
    """
    real_iterdir = Path.iterdir

    def fake_iterdir(self: Path) -> object:
        if self.resolve() == (root / "docs").resolve():
            raise PermissionError("EACCES")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)
    outcome = file_tools.list_directory(root, ".", depth=2)
    assert "读不了这个目录" in outcome.content
    assert "notes.md" in outcome.content


def test_dangling_symlink_is_listed_as_zero_bytes(root: Path) -> None:
    """指向已删除文件的链接：`is_dir()` 返回 False，随后 `stat()` 抛 FileNotFoundError。

    那一次 `stat()` 失败不该让整个列表变成「读不了这个目录」—— 条目还是存在的，
    只是大小问不出来。用真悬空链接而不是 monkeypatch `Path.stat`：后者会让排序
    阶段（`key=is_dir`）先炸，测到的就变成另一个分支了。
    """
    link = root / "dangling.md"
    try:
        link.symlink_to(root / "gone.md")
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")

    outcome = file_tools.list_directory(root)
    assert "0 B dangling.md" in outcome.content
    assert "读不了这个目录" not in outcome.content


# ------------------------------------------------------------- 搜索时的异常


def test_search_skips_a_symlink_that_points_outside(root: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("x", encoding="utf-8")
    link = root / "leak.md"
    try:
        link.symlink_to(secret)
    except OSError:  # pragma: no cover
        pytest.skip("这台机器建不了符号链接")
    outcome = file_tools.search_files(root, "*.md")
    assert "leak.md" not in outcome.content
    assert "notes.md" in outcome.content


def test_search_skips_a_directory_that_matches_the_glob(root: Path) -> None:
    """`*` 也会匹配目录，目录要从结果里排掉（模型要的是文件路径）。"""
    (root / "adirectory.md").mkdir()
    outcome = file_tools.search_files(root, "*.md")
    assert "adirectory.md" not in outcome.content


def test_search_skips_a_candidate_whose_stat_fails(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self.name == "notes.md":
            raise OSError("stat 失败")
        return real_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    outcome = file_tools.search_files(root, "*.md")
    assert "notes.md" not in outcome.content


def test_search_glob_failure_is_reported(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_glob(self: Path, _pattern: str) -> object:
        raise OSError("EIO")

    monkeypatch.setattr(Path, "glob", fake_glob)
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_files(root, "*.md")
    assert "搜索" in str(excinfo.value) and "时出错" in str(excinfo.value)


# ------------------------------------------------------------- pattern 校验


def test_pattern_with_a_null_byte_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_files(root, "a\x00b.md")
    assert "空字节" in str(excinfo.value)


def test_pattern_with_a_drive_letter_is_rejected(root: Path) -> None:
    with pytest.raises(FileAccessError):
        file_tools.search_files(root, "C:/Windows/**/*.dll")


def test_pattern_with_a_backslash_escape_is_rejected(root: Path) -> None:
    """Windows 风格的分隔符也要认（模型经常写 `..\\\\x`）。"""
    with pytest.raises(FileAccessError) as excinfo:
        file_tools.search_files(root, "..\\secret\\*.txt")
    assert "不能用 .." in str(excinfo.value)


def test_search_skips_an_entry_whose_name_is_a_noise_dir(root: Path) -> None:
    """名字落在忽略表里的**文件**也要跳过。

    正常不会有人建一个叫 `node_modules` 的普通文件，但 `*` 这类宽模式会把目录和
    文件一视同仁地喂进来，忽略判断必须在最前面做一次 —— 不然一个叫
    `__pycache__` 的目录会在后面的 `is_file()` 之前就被列出。
    """
    (root / "node_modules").write_text("我不是目录", encoding="utf-8")
    (root / "keep.md").write_text("x", encoding="utf-8")

    outcome = file_tools.search_files(root, "*")
    assert "node_modules" not in outcome.content
    assert "keep.md" in outcome.content
