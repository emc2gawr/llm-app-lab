"""W8-F2：原生对话框与「新建工作区」的测试。

原生对话框这一层的测试策略要专门说一下：**不可能真的弹出一个窗口**（CI 上没有
显示器、本地弹出来也会卡住整个测试跑）。所以测三件事，而不是测"能不能弹"：

1. **命令行拼得对不对**：每个平台的分支都用假的 `subprocess.run` 截住 argv，
   断言参数表里有关键项（Windows 上必须有 `-STA`，否则 PowerShell 直接抛
   `Current thread must be set to single thread apartment (STA) mode`；
   zenity 必须有 `--directory`，少了它用户能选到一个文件并把它当目录）。
2. **取消与失败必须分开**：空输出 = 用户取消 → `None`；命令不存在 / 无 GUI /
   超时 → 抛异常。混成同一个结果会让"对话框根本没出现"表现为"用户自己取消了"。
3. **互斥锁真的排他**：抢到锁之后第二次调用必须报 `DirectoryPickerBusy`，
   而不是两个模态窗口叠在一起。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lab import native_dialog as nd
from lab.api import settings_routes as sr
from lab.core.errors import ConfigError


class _Completed:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


class _Recorder:
    """假的 `subprocess.run`：记录 argv、返回固定 stdout。

    写成可调用对象而不是 `lambda`：`lambda argv, **_: (calls.append(...), x)[1]`
    这种写法会被 mypy 的 `func-returns-value` 拦（`list.append` 返回 None），
    而且确实难读。
    """

    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_: Any) -> _Completed:
        self.calls.append(list(argv))
        return _Completed(self.stdout, self.returncode)


def _install(monkeypatch: pytest.MonkeyPatch, stdout: str = "") -> _Recorder:
    recorder = _Recorder(stdout)
    monkeypatch.setattr(nd.subprocess, "run", recorder)
    return recorder


# ---------------------------------------------------------------- 平台选择


def test_platform_picker_maps_each_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert nd._platform_picker()[0] == "windows"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert nd._platform_picker()[0] == "macos"
    monkeypatch.setattr(sys, "platform", "linux")
    assert nd._platform_picker()[0] == "linux"


# ---------------------------------------------------------------- Windows


def test_windows_picker_uses_sta_and_folder_dialog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    recorder = _install(monkeypatch, r"C:\Users\me\projects")

    assert nd.pick_directory() == str(Path(r"C:\Users\me\projects").resolve())

    argv = recorder.calls[0]
    assert argv[0] == "powershell"
    # -STA 缺了 PowerShell 会直接报 Current thread must be set to single
    # thread apartment (STA) mode，对话框根本不出现。
    assert "-STA" in argv
    assert "-NoProfile" in argv
    script = argv[-1]
    assert "FolderBrowserDialog" in script
    assert "ShowNewFolderButton" in script


def test_windows_picker_escapes_single_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    """标题里带单引号不能把 PowerShell 脚本提前闭合。"""
    monkeypatch.setattr(sys, "platform", "win32")
    recorder = _install(monkeypatch, "")

    assert nd.pick_directory(title="it's here") is None
    assert "it''s here" in recorder.calls[0][-1]


# ---------------------------------------------------------------- macOS


def test_macos_picker_uses_osascript(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    recorder = _install(monkeypatch, "/Users/me/code")

    assert nd.pick_directory() == str(Path("/Users/me/code").resolve())
    assert recorder.calls[0][0] == "osascript"
    assert "choose folder" in recorder.calls[0][2]


# ---------------------------------------------------------------- Linux


def test_linux_picker_prefers_zenity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        nd.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None
    )
    recorder = _install(monkeypatch, "/home/me/src")

    assert nd.pick_directory() == str(Path("/home/me/src").resolve())
    assert recorder.calls[0][0] == "zenity"
    # 少了 --directory，用户能选到一个文件并把它当目录用。
    assert "--directory" in recorder.calls[0]


def test_linux_picker_falls_back_to_kdialog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        nd.shutil, "which", lambda name: "/usr/bin/kdialog" if name == "kdialog" else None
    )
    recorder = _install(monkeypatch, "/home/me/src")

    nd.pick_directory()
    assert recorder.calls[0][0] == "kdialog"
    assert "--getexistingdirectory" in recorder.calls[0]


def test_linux_falls_back_to_tk_when_no_helpers_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: None)
    touched: list[str] = []

    def fake_tk(title: str) -> str:
        touched.append(title)
        return "/tmp/x"

    monkeypatch.setattr(nd, "_pick_tk", fake_tk)

    assert nd.pick_directory() == "/tmp/x"
    assert touched == ["选择工作目录"]


# ---------------------------------------------------------------- 取消 vs 失败


def test_empty_output_means_user_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    """空输出 = 用户点了取消，不是错误。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")
    _install(monkeypatch, "   \n")

    assert nd.pick_directory() is None


def test_nonzero_exit_is_treated_as_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """zenity/kdialog 取消时退出码非 0，但这是正常路径。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")
    _install(monkeypatch, "")

    assert nd.pick_directory() is None


def test_missing_command_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")

    def fake_run(argv: list[str], **_: Any) -> _Completed:
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(nd.subprocess, "run", fake_run)
    with pytest.raises(nd.DirectoryPickerUnavailable) as excinfo:
        nd.pick_directory()
    assert "找不到命令" in str(excinfo.value)


def test_oserror_becomes_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")

    def fake_run(argv: list[str], **_: Any) -> _Completed:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(nd.subprocess, "run", fake_run)
    with pytest.raises(nd.DirectoryPickerUnavailable) as excinfo:
        nd.pick_directory()
    assert "运行 zenity 失败" in str(excinfo.value)


def test_timeout_becomes_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")

    def fake_run(argv: list[str], **_: Any) -> _Completed:
        raise subprocess.TimeoutExpired(argv[0], nd.DIALOG_TIMEOUT_S)

    monkeypatch.setattr(nd.subprocess, "run", fake_run)
    with pytest.raises(nd.DirectoryPickerUnavailable) as excinfo:
        nd.pick_directory()
    # 文案必须给出下一步：用户看到"超时"不知道该干什么。
    assert "新建工作区" in str(excinfo.value)


# ---------------------------------------------------------------- tk 兜底


def test_tk_without_module_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: None)

    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("tkinter", "tkinter.filedialog"):
            raise ImportError("no tkinter")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(nd.DirectoryPickerUnavailable) as excinfo:
        nd.pick_directory()
    assert "tkinter" in str(excinfo.value)


def test_tk_without_display_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """WSL / SSH 里没有 DISPLAY 时会 TclError，那要说清是环境问题。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: None)

    import tkinter

    class _Boom:
        def __init__(self) -> None:
            raise tkinter.TclError("no display name and no $DISPLAY environment variable")

    monkeypatch.setattr(tkinter, "Tk", _Boom)
    with pytest.raises(nd.DirectoryPickerUnavailable) as excinfo:
        nd.pick_directory()
    assert "打不开图形界面" in str(excinfo.value)


def test_tk_destroys_the_root_even_when_dialog_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """askdirectory 抛异常时也必须 destroy，否则下次调用拿到半死的解释器。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: None)

    import tkinter
    from tkinter import filedialog

    events: list[str] = []

    class _Root:
        def withdraw(self) -> None:
            events.append("withdraw")

        def attributes(self, *_: Any) -> None:
            events.append("attributes")

        def destroy(self) -> None:
            events.append("destroy")

    monkeypatch.setattr(tkinter, "Tk", _Root)

    def boom(**_: Any) -> str:
        events.append("ask")
        raise RuntimeError("dialog exploded")

    monkeypatch.setattr(filedialog, "askdirectory", boom)
    with pytest.raises(RuntimeError, match="dialog exploded"):
        nd.pick_directory()
    assert events == ["withdraw", "attributes", "ask", "destroy"]


def test_tk_returns_none_when_user_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: None)

    import tkinter
    from tkinter import filedialog

    class _Root:
        def withdraw(self) -> None: ...

        def attributes(self, *_: Any) -> None: ...

        def destroy(self) -> None: ...

    monkeypatch.setattr(tkinter, "Tk", _Root)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **_: "")
    assert nd.pick_directory() is None


# ---------------------------------------------------------------- 互斥


def test_second_dialog_is_rejected_while_one_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两个模态窗口叠在一起时用户会以为操作完成了。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")

    def slow(title: str) -> str:
        # 模拟"对话框还开着"：此时另一个线程来抢锁必须失败。
        with pytest.raises(nd.DirectoryPickerBusy):
            nd.pick_directory()
        return "/tmp/slow"

    monkeypatch.setattr(nd, "_pick_linux", slow)
    assert nd.pick_directory() == "/tmp/slow"


def test_lock_is_released_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """抛异常之后锁必须还回来，否则后面永远弹不出来。"""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd.shutil, "which", lambda name: "/usr/bin/zenity")

    def boom(title: str) -> str:
        raise nd.DirectoryPickerUnavailable("nope")

    monkeypatch.setattr(nd, "_pick_linux", boom)
    with pytest.raises(nd.DirectoryPickerUnavailable):
        nd.pick_directory()

    monkeypatch.setattr(nd, "_pick_linux", lambda title: "/tmp/ok")
    assert nd.pick_directory() == "/tmp/ok"


def test_result_is_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(nd, "_pick_linux", lambda title: "/tmp/a/../b")
    assert nd.pick_directory() == str(Path("/tmp/b").resolve())


def test_errors_are_config_errors() -> None:
    """两个异常都必须继承 ConfigError，才有统一的 500 错误体。"""
    assert issubclass(nd.DirectoryPickerUnavailable, ConfigError)
    assert issubclass(nd.DirectoryPickerBusy, ConfigError)
    assert nd.DirectoryPickerUnavailable("x").code == "directory_picker_unavailable"
    assert nd.DirectoryPickerBusy("x").code == "directory_picker_busy"


# ---------------------------------------------------------------- 新建工作区


def test_workspace_route_creates_and_selects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lab import workspace

    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "workspaces")
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")

    response = workspace.create_workspace("我的项目")
    assert response.state == "ok"
    assert response.path == (tmp_path / "workspaces" / "我的项目").resolve()
    assert (tmp_path / "workspaces" / "我的项目").is_dir()


def test_workspace_route_rejects_bad_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lab import workspace

    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "workspaces")
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")

    for bad in ("", "  ", ".", "..", "a/b", "a\\b", "a:b", "x" * 65, "trailing."):
        with pytest.raises(workspace.InvalidWorkingDirectory):
            workspace.validate_workspace_name(bad)


def test_workspace_route_body_limit_matches_constant() -> None:
    """路由层的 max_length 必须与业务常量一致，否则两处会分叉。"""
    from lab import workspace

    field = sr.WorkspaceBody.model_fields["name"]
    limits = [m.max_length for m in field.metadata if hasattr(m, "max_length")]
    assert workspace.MAX_WORKSPACE_NAME in limits


def test_workspace_reuses_an_existing_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点两次「新建」不该报错：用户想要的就是"用这个目录"。"""
    from lab import workspace

    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "workspaces")
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")

    first = workspace.create_workspace("demo")
    (tmp_path / "workspaces" / "demo" / "notes.md").write_text("hi", encoding="utf-8")
    second = workspace.create_workspace("demo")

    assert first.path == second.path
    assert second.state == "ok"
    # 复用绝不能清空目录内容。
    assert (tmp_path / "workspaces" / "demo" / "notes.md").read_text(encoding="utf-8") == "hi"
