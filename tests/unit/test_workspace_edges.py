"""给 workspace 的三个未覆盖分支补测试（W8-F2）。

覆盖率报告点出来的四处：`_state_of(None)`、`validate_working_directory` 的
`resolve(strict=True)` 失败分支、`workspaces_dir()` 本体（所有测试都 patch 了它，
所以它从没真跑过）、`create_workspace` 的 mkdir OSError 分支。

最后那条尤其重要：目录建不出来（权限、磁盘满、路径被占用）时如果不转成
`InvalidWorkingDirectory`，用户会收到一个 500 + "这是程序自身的问题"，
而真正的原因是他没有那个目录的写权限。
"""

from pathlib import Path

import pytest

from lab import workspace


def test_state_of_none_is_unset() -> None:
    """`_state_of(None)` 必须给 unset 而不是崩。"""
    assert workspace._state_of(None) == "unset"


def test_validate_working_directory_reports_resolve_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`resolve(strict=True)` 抛 OSError 时要转成人话，不是 500。"""
    target = tmp_path / "exists"
    target.mkdir()

    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == target:
            raise OSError(5, "I/O error")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(workspace.InvalidWorkingDirectory) as excinfo:
        workspace.validate_working_directory(str(target))
    assert "目录无法解析" in str(excinfo.value)


def test_workspaces_dir_uses_the_app_data_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`workspaces_dir()` 本体要真跑一次：所有别的测试都 patch 了它。"""
    monkeypatch.setattr(workspace, "app_data_dir", lambda: tmp_path / "data")
    assert workspace.workspaces_dir() == tmp_path / "data" / workspace.WORKSPACES_DIRNAME
    assert workspace.WORKSPACES_DIRNAME == "workspaces"


def test_create_workspace_reports_mkdir_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """建目录失败（权限/磁盘满）必须说清是哪个路径建不了。"""
    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "workspaces")
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")

    def boom(*_: object, **__: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", boom)
    with pytest.raises(workspace.InvalidWorkingDirectory) as excinfo:
        workspace.create_workspace("demo")
    assert "建不了工作区" in str(excinfo.value)
    assert "Permission denied" in str(excinfo.value)
