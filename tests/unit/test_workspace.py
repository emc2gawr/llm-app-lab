"""W8-B2：`lab.workspace` 的读写、校验、降级。

为什么这一组要测「坏文件怎么办」：`settings.json` 是给用户手改的（因为它是
一个明文 JSON，就在数据目录里）。手改就会改错，改错之后的表现必须是
「按未设置处理 + 说明原因」，而不是整个应用起不来或者文件工具莫名消失。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lab import workspace
from lab.core.errors import InvalidWorkingDirectory, WorkingDirectoryNotFound

#: `isolated` fixture 会把 `workspace.settings_path` 换掉，所以要留一份真身来测它。
_REAL_SETTINGS_PATH = workspace.settings_path


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把设置文件指到 tmp_path；同时清掉可能从真机环境漏进来的变量。"""
    target = tmp_path / "settings.json"
    monkeypatch.setattr(workspace, "settings_path", lambda: target)
    monkeypatch.delenv("LAB_DATA_DIR", raising=False)
    return target


# ------------------------------------------------------------------ 路径与默认值


def test_settings_path_lives_in_the_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`settings_path()` 必须跟着 `lab.paths.app_data_dir()` 走。

    钉这一条是因为 A1 之后数据目录有三个候选（LAB_DATA_DIR / 仓库 data / 平台目录），
    如果这里写死任何一个，换一种部署方式就会读到别处的设置。
    """
    monkeypatch.setattr(workspace, "app_data_dir", lambda: tmp_path / "data")
    assert _REAL_SETTINGS_PATH() == tmp_path / "data" / "settings.json"


def test_default_state_is_unset(isolated: Path) -> None:
    value = workspace.load()
    assert value.path is None
    assert value.state == "unset"
    assert not isolated.exists()


def test_unset_to_public_shape(isolated: Path) -> None:
    assert workspace.load().to_public() == {"working_directory": None, "state": "unset"}


# ------------------------------------------------------------------ 保存与读回


def test_set_and_reload_round_trips(isolated: Path, tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    saved = workspace.set_working_directory(str(root))
    assert saved.state == "ok"
    assert saved.path == root.resolve()

    again = workspace.load()
    assert again.path == root.resolve()
    assert again.state == "ok"
    assert again.to_public()["working_directory"] == str(root.resolve())


def test_saved_file_is_plain_json_with_version(isolated: Path, tmp_path: Path) -> None:
    """文件内容就是给人看的：`version` + `working_directory` 两个键。"""
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))

    payload = json.loads(isolated.read_text(encoding="utf-8"))
    assert payload == {
        "version": workspace.SETTINGS_VERSION,
        "working_directory": str(root.resolve()),
    }


def test_save_is_atomic_and_leaves_no_tmp_file(isolated: Path, tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))
    leftovers = list(isolated.parent.glob("settings.json*"))
    assert leftovers == [isolated]


def test_set_twice_overwrites(isolated: Path, tmp_path: Path) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    workspace.set_working_directory(str(first))
    workspace.set_working_directory(str(second))
    assert workspace.load().path == second.resolve()


def test_clear_resets_to_unset(isolated: Path, tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))
    cleared = workspace.clear_working_directory()
    assert cleared.state == "unset"
    assert cleared.path is None
    assert workspace.load().state == "unset"


def test_clear_when_never_set_does_not_raise(isolated: Path) -> None:
    assert workspace.clear_working_directory().state == "unset"


# ------------------------------------------------------------------ 校验


def test_relative_path_is_rejected(isolated: Path) -> None:
    """相对路径会随进程 cwd 漂移，必须拒绝。"""
    with pytest.raises(InvalidWorkingDirectory) as excinfo:
        workspace.set_working_directory("work")
    assert "绝对路径" in str(excinfo.value)
    assert not isolated.exists()


def test_empty_string_is_rejected(isolated: Path) -> None:
    with pytest.raises(InvalidWorkingDirectory):
        workspace.set_working_directory("   ")


def test_null_byte_is_rejected(isolated: Path) -> None:
    with pytest.raises(InvalidWorkingDirectory):
        workspace.set_working_directory("/tmp/a\x00b")


def test_missing_directory_is_not_found(isolated: Path, tmp_path: Path) -> None:
    with pytest.raises(WorkingDirectoryNotFound) as excinfo:
        workspace.set_working_directory(str(tmp_path / "nope"))
    assert "不存在" in str(excinfo.value)


def test_file_is_rejected_as_working_directory(isolated: Path, tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(InvalidWorkingDirectory) as excinfo:
        workspace.set_working_directory(str(target))
    assert "是文件，不是目录" in str(excinfo.value)


def test_tilde_is_expanded(isolated: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`~/work` 要能用：用户在输入框里就是这么打的。"""
    fake_home = tmp_path / "home"
    (fake_home / "work").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    saved = workspace.set_working_directory("~/work")
    assert saved.path == (fake_home / "work").resolve()


def test_trailing_separator_is_normalized(isolated: Path, tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    saved = workspace.set_working_directory(str(root) + os.sep)
    assert saved.path == root.resolve()


def test_symlinked_directory_is_resolved_to_its_target(isolated: Path, tmp_path: Path) -> None:
    """符号链接本身不是问题，**指向哪儿**才是。这里钉住它被解析成真实路径。"""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:  # pragma: no cover - Windows 无权限时跳过
        pytest.skip("这台机器建不了符号链接")
    saved = workspace.set_working_directory(str(link))
    assert saved.path == real.resolve()


# ------------------------------------------------------------------ 坏文件降级


def test_missing_directory_after_config_reports_missing(isolated: Path, tmp_path: Path) -> None:
    """配过之后目录被删：必须报 `missing`，不能变成 `unset`。

    两者的区别是用户能不能排查：`missing` 会显示「你之前配的是 X，它不在了」，
    `unset` 只显示「没设置」—— 用户会以为自己没配过，然后重新配一遍。
    """
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))
    root.rmdir()

    value = workspace.load()
    assert value.state == "missing"
    assert value.path == root.resolve()


def test_invalid_json_degrades_with_reason(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text("{not json,", encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is not None
    assert "不是合法 JSON" in problem


def test_non_object_top_level_degrades(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text("[1, 2, 3]", encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is not None
    assert "顶层应该是对象" in problem


def test_non_string_value_degrades(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text('{"version": 1, "working_directory": 42}', encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is not None
    assert "不是字符串" in problem


def test_null_value_is_simply_unset(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text('{"version": 1, "working_directory": null}', encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is None


def test_blank_value_is_simply_unset(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text('{"version": 1, "working_directory": "   "}', encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is None


def test_relative_path_in_the_file_is_reported(isolated: Path) -> None:
    """文件被手改成了相对路径：报出来，不要拿 cwd 去解析。"""
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text('{"version": 1, "working_directory": "work"}', encoding="utf-8")

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is not None
    assert "不是绝对路径" in problem


def test_unreadable_file_degrades(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text("{}", encoding="utf-8")

    def boom(*_args: object, **_kwargs: object) -> str:
        raise PermissionError("没有权限")

    monkeypatch.setattr(Path, "read_text", boom)

    value, problem = workspace.load_with_problem()
    assert value.state == "unset"
    assert problem is not None
    assert "读不了" in problem


def test_load_logs_the_problem(isolated: Path, caplog: pytest.LogCaptureFixture) -> None:
    """`load()` 吞掉 problem，但必须留一条日志。

    否则「文件坏了」这件事在运行期完全不可见：工具不注册、界面显示未设置，
    而日志里什么都没有。
    """
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text("{bad", encoding="utf-8")
    with caplog.at_level("WARNING", logger="lab.workspace"):
        workspace.load()
    assert any("设置文件有问题" in record.message for record in caplog.records)


# ------------------------------------------------------------------ configured_root


def test_configured_root_returns_none_when_unset(isolated: Path) -> None:
    assert workspace.configured_root() is None


def test_configured_root_returns_the_path(isolated: Path, tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))
    assert workspace.configured_root() == root.resolve()


def test_configured_root_still_returns_a_vanished_path(isolated: Path, tmp_path: Path) -> None:
    """目录没了也返回它 —— 调用方靠这个值把工具注册上、并在调用时报错。"""
    root = tmp_path / "work"
    root.mkdir()
    workspace.set_working_directory(str(root))
    root.rmdir()
    assert workspace.configured_root() == root.resolve()


def test_configured_root_is_none_for_a_broken_file(isolated: Path) -> None:
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text("not json", encoding="utf-8")
    assert workspace.configured_root() is None


def test_unresolvable_directory_is_reported(
    isolated: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`resolve(strict=True)` 抛错时（例如某一环是断掉的符号链接）要说明原因。

    这条不是凑覆盖率：用户从文件管理器复制来的路径里带一个已删除的中间目录时，
    报「目录无法解析」比让它走到后面变成「不存在」更接近事实 —— 目录可能就在那儿，
    只是中间那一段链接断了。
    """
    target = tmp_path / "broken"
    target.mkdir()
    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if strict and self.name == "broken":
            raise OSError("ENOENT: 中间那一环不存在")
        return real_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(InvalidWorkingDirectory) as excinfo:
        workspace.set_working_directory(str(target))
    assert "目录无法解析" in str(excinfo.value)
