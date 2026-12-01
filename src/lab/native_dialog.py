"""调系统原生「选择文件夹」对话框；浏览器拿不到绝对路径，所以由本机后端弹窗。

取消返回 `None`，弹不出来抛 `DirectoryPickerUnavailable`；进程级锁保证同时只有一个，Windows/macOS 走系统脚本、Linux 兜底 tkinter。"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path

from lab.core.errors import ConfigError

#: 等用户操作的上限：只为避免请求永远挂着。
DIALOG_TIMEOUT_S: float = 600.0

#: 同时只允许一个对话框。
_DIALOG_LOCK = threading.Lock()


class DirectoryPickerUnavailable(ConfigError):
    """这台机器上没法弹原生对话框（继承 ConfigError → 500：是环境缺 GUI，不是用户操作错）。"""

    code = "directory_picker_unavailable"


class DirectoryPickerBusy(ConfigError):
    """已经有一个选择对话框开着。"""

    code = "directory_picker_busy"


def _run(argv: list[str]) -> str | None:
    """跑一个会返回「路径或空」的命令。空输出 = 用户取消。"""
    try:
        completed = subprocess.run(  # noqa: S603 - 参数表来自本模块，不含用户输入
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DIALOG_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError as exc:
        raise DirectoryPickerUnavailable(f"找不到命令 {argv[0]}：{exc}") from exc
    except OSError as exc:
        raise DirectoryPickerUnavailable(f"运行 {argv[0]} 失败：{exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise DirectoryPickerUnavailable(
            f"等待选择文件夹超过 {DIALOG_TIMEOUT_S:.0f} 秒，操作已放弃。"
            "可以重新点一次，或者改用「新建工作区」。"
        ) from exc

    # 退出码非 0 在 zenity/kdialog 上就是「取消」，不当错误。
    chosen = completed.stdout.strip()
    if not chosen:
        return None
    return chosen


def _pick_windows(title: str) -> str | None:
    script = (
        "Add-Type -AssemblyName System.Windows.Forms | Out-Null;"
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
        f"$d.Description = {_ps_single_quote(title)};"
        "$d.ShowNewFolderButton = $true;"
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
        "{ Write-Output $d.SelectedPath }"
    )
    return _run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            script,
        ]
    )


def _ps_single_quote(text: str) -> str:
    """把文本变成 PowerShell 单引号字面量：单引号内只认 `''` 转义，比双引号安全。"""
    return "'" + text.replace("'", "''") + "'"


def _pick_macos(title: str) -> str | None:
    script = f'POSIX path of (choose folder with prompt "{title}")'
    return _run(["osascript", "-e", script])


def _pick_linux(title: str) -> str | None:
    if shutil.which("zenity"):
        return _run(
            [
                "zenity",
                "--file-selection",
                "--directory",
                f"--title={title}",
            ]
        )
    if shutil.which("kdialog"):
        return _run(["kdialog", "--getexistingdirectory", str(Path.home()), "--title", title])
    return _pick_tk(title)


def _pick_tk(title: str) -> str | None:
    """最后一道兜底：tkinter。没装 tk 时会 ImportError。"""
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError as exc:
        raise DirectoryPickerUnavailable(
            "这台机器上没有可用的图形对话框（没装 tkinter，也没找到 zenity/kdialog）。"
        ) from exc

    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        # 无 DISPLAY / 无窗口站时会到这里，最常见的就是在 WSL 或 SSH 里跑。
        raise DirectoryPickerUnavailable(
            f"打不开图形界面：{exc}。如果你在远程终端或无桌面的环境里跑这个应用，原生对话框用不了。"
        ) from exc

    try:
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title=title, mustexist=True)
    finally:
        # destroy 必须无条件执行：留着半死的 Tk 实例会让下一次调用拿到坏解释器。
        root.destroy()
    return chosen or None


def _platform_picker() -> tuple[str, object]:
    if sys.platform == "win32":
        return "windows", _pick_windows
    if sys.platform == "darwin":
        return "macos", _pick_macos
    return "linux", _pick_linux


def pick_directory(*, title: str = "选择工作目录") -> str | None:
    """弹原生对话框，返回绝对路径；取消返回 `None`，弹不出来或已有对话框在开会抛异常。"""
    if not _DIALOG_LOCK.acquire(blocking=False):
        raise DirectoryPickerBusy("已经有一个选择文件夹的窗口开着了。先处理那个，或者关掉它再试。")
    try:
        _, picker = _platform_picker()
        chosen = picker(title)  # type: ignore[operator]
    finally:
        _DIALOG_LOCK.release()

    if chosen is None:
        return None
    # 有些对话框（zenity 某些版本）返回带尾部分隔符的路径，去掉才能和手打/设置里的写法一致。
    return str(Path(chosen).expanduser().resolve())


__all__ = [
    "DIALOG_TIMEOUT_S",
    "DirectoryPickerBusy",
    "DirectoryPickerUnavailable",
    "pick_directory",
]
