"""W8-F2：调系统原生的「选择文件夹」对话框。

**为什么这件事必须由后端做**：浏览器出于安全考虑永远拿不到文件夹的绝对路径
（`<input type="file" webkitdirectory>` 只给相对路径 + 文件句柄，`showDirectoryPicker`
给的也是句柄而不是路径）。而我们的文件工具要的是一个绝对路径字符串。所以要
么让用户手打（当前这版，用户在 Windows 上打 `E:\\learn` 很容易打错），要么由
**跑在本机上的后端**弹一个原生对话框，把用户选中的路径带回来。这是本地应用
才有的能力，也正是它值得做的原因 —— 换成 SaaS 就没有这条路。

按平台分四条实现，**故意不统一成一个**：每个平台的原生对话框都是那个平台的
一部分，用 tkinter 在所有平台上"统一"反而会得到三个平台都不像的东西
（Windows 上 tkinter 的对话框不是资源管理器风格、也没有左侧快捷方式）。

1. Windows：PowerShell 的 `System.Windows.Forms.FolderBrowserDialog`。这是
   资源管理器同款，用户熟悉。`-STA` 必须加，否则会抛
   `Current thread must be set to single thread apartment (STA) mode`。
2. macOS：`osascript` 的 `choose folder`，系统原生。
3. Linux：优先 `zenity`（GNOME 系默认有），其次 `kdialog`（KDE 系）。
4. 兜底：tkinter 的 `askdirectory`。它不进子进程、不依赖外部命令，只要
   python 装了 tk 就能用（官方安装包默认带）。放在最后是因为它的观感最差。

**取消要能被区分出来**：用户按「取消」不是错误，返回 `None` 就够；但"根本没弹
出来"（没有 GUI、命令不存在、超时）是错误，必须抛。把两者混成 `None` 会让
界面在对话框压根没出现时表现得像用户自己取消了 —— 用户会以为是自己点错了位置。

**一次只允许一个对话框**：HTTP 请求可能并发（用户双击了按钮、或者两个标签页）。
两个模态对话框叠在一起时，用户关掉上面那个会以为操作完成了。所以进程级
`threading.Lock` 做互斥，抢不到的直接报错。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path

from lab.core.errors import ConfigError

#: 对话框等用户操作，可能很久。给一个上限只为避免请求永远挂着（用户把窗口
#: 拖到第二个显示器就再也没回来）。
DIALOG_TIMEOUT_S: float = 600.0

#: 同时只允许一个对话框。
_DIALOG_LOCK = threading.Lock()


class DirectoryPickerUnavailable(ConfigError):
    """这台机器上没法弹原生对话框。

    继承 `ConfigError`（→ 500）而不是一个新的 4xx：这不是用户操作错了，
    是运行环境缺少 GUI 能力。用户能做的只有"改用新建工作区"或手打路径，
    所以文案里必须给出这两条出路。
    """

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
    """把一段文本变成 PowerShell 单引号字面量。

    单引号里 PowerShell 只认 `''` 这一个转义（两个单引号 = 一个单引号），
    双引号、`$`、反引号全是字面量 —— 所以比双引号安全得多。
    """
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
        # destroy 必须无条件执行：抛异常时留着这个 Tk 实例会让下一次调用
        # 拿到一个已经半死的解释器。
        root.destroy()
    return chosen or None


def _platform_picker() -> tuple[str, object]:
    if sys.platform == "win32":
        return "windows", _pick_windows
    if sys.platform == "darwin":
        return "macos", _pick_macos
    return "linux", _pick_linux


def pick_directory(*, title: str = "选择工作目录") -> str | None:
    """弹原生对话框，返回用户选中的绝对路径；取消返回 `None`。

    抛 `DirectoryPickerBusy`（已有一个开着）或 `DirectoryPickerUnavailable`
    （这台机器弹不出来）。
    """
    if not _DIALOG_LOCK.acquire(blocking=False):
        raise DirectoryPickerBusy("已经有一个选择文件夹的窗口开着了。先处理那个，或者关掉它再试。")
    try:
        _, picker = _platform_picker()
        chosen = picker(title)  # type: ignore[operator]
    finally:
        _DIALOG_LOCK.release()

    if chosen is None:
        return None
    # 某些对话框会返回带尾部分隔符的路径（zenity 在某些版本上会）。
    # 去掉之后才能和用户手打/设置文件里的写法一致，否则同一个目录会显示成
    # 两个不同的字符串，`state` 判断和去重都会各自出错。
    return str(Path(chosen).expanduser().resolve())


__all__ = [
    "DIALOG_TIMEOUT_S",
    "DirectoryPickerBusy",
    "DirectoryPickerUnavailable",
    "pick_directory",
]
