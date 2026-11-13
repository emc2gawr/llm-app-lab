"""W8-B2：用户设置（目前只有「工作目录」一项）。

为什么要单独落 `data/settings.json`，而不是塞进 `.env`：

1. `.env` 是**部署**配置（数据库地址、密钥、上游地址），改它必须重启进程；
   而工作目录是用户在界面上随时改的**运行时**设置，改完下一个请求就该生效。
2. 两者的回滚语义不同：`.env` 回滚是「把服务恢复到上次部署的样子」，
   `settings.json` 回滚是「把沙箱根换回上一个目录」。混在一起之后，
   「恢复配置」就变成一件没人敢做的事。
3. `.env` 里放用户输入还得处理引号、换行、转义 —— 而路径带空格是常态。

风格照 `lab.providers.store`：JSON 明文、原子写、坏文件降级而不报废整个应用。
这里**不** chmod 0600：文件里没有密钥，只有用户自己选的路径，目录权限已经够了；
强制 0600 反而会让「换一个 OS 用户跑」变成需要手工 chmod 的坑。

状态分三种（对应 DSH `working-directory.md` 的 `get` / `ensure` 二分法再加
「没配」）：

- `unset`：从没配过。此时**不注册**文件工具（见 `agent/file_tools.py`），
  用户不会看到三个永远报错的工具。
- `ok`：配了，目录还在，可以正常用。
- `missing`：配过，但目录现在不在（被移动、改名、所在磁盘没挂上）。
  这时仍然注册工具，每次调用返回「目录不存在，请到设置页重新选择」——
  比「工具凭空消失」更容易排查。
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from lab.core.errors import InvalidWorkingDirectory, WorkingDirectoryNotFound
from lab.paths import app_data_dir

logger = logging.getLogger(__name__)

#: 文件格式版本。留着而不是省掉：将来加字段时，老文件缺这个键就按 1 读。
SETTINGS_VERSION: Final[int] = 1

#: 「新建工作区」把新目录建在这下面（相对 `app_data_dir()`）。
#: 名字用英文 `workspaces` 而不是 `工作区`：它是个路径片段，会出现在
#: `list_directory` 的输出和模型看到的工具结果里，混排中文在某些等宽
#: 字体里对不齐，也会让模型的路径拼接更容易出错。
WORKSPACES_DIRNAME: Final[str] = "workspaces"

#: 新建工作区时名字的长度上限。定成一个明确的值而不是靠文件系统报错。
MAX_WORKSPACE_NAME: Final[int] = 64

#: 工作目录的三种状态。
WorkingDirectoryState = Literal["unset", "ok", "missing"]


def settings_path() -> Path:
    """运行期数据目录下的 `settings.json`（见 `lab.paths.app_data_dir`）。

    仍然是**函数**而不是模块级常量：测试靠 monkeypatch 这个名字指向 tmp_path
    来隔离（`tests/unit/test_workspace.py`），常量就替换不掉了。
    """
    return app_data_dir() / "settings.json"


@dataclass(frozen=True)
class WorkingDirectory:
    """工作目录的当前值 + 它此刻的状态。

    `path` 与 `state` 分开而不是只存路径：路径存在不等于目录存在。
    `to_public()` 就是设置页 GET 的响应体，前端靠 `state` 决定是显示
    「未设置」、正常路径，还是「这个目录找不到了，请重新选择」。
    """

    path: Path | None = None
    state: WorkingDirectoryState = "unset"

    @classmethod
    def unset(cls) -> WorkingDirectory:
        return cls(None, "unset")

    def to_public(self) -> dict[str, Any]:
        return {
            "working_directory": str(self.path) if self.path is not None else None,
            "state": self.state,
        }


def _state_of(path: Path | None) -> WorkingDirectoryState:
    if path is None:
        return "unset"
    return "ok" if path.is_dir() else "missing"


def load_with_problem() -> tuple[WorkingDirectory, str | None]:
    """读设置；返回 (值, 问题说明)。问题说明只给设置页看，不发给模型。

    为什么不像 `providers.store` 那样把坏记录静默跳过：这里只有一个字段，
    读不出来就是「用户设置失效了」，而失效会直接表现成「文件工具不见了」。
    静默跳过的话，用户看到的症状和「从来没配过」一模一样，没法排查。
    """
    path = settings_path()
    if not path.exists():
        return WorkingDirectory.unset(), None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return WorkingDirectory.unset(), f"读不了 {path}：{type(exc).__name__}: {exc}"
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        return WorkingDirectory.unset(), f"{path} 不是合法 JSON（第 {exc.lineno} 行）：{exc.msg}"
    if not isinstance(raw, dict):
        return WorkingDirectory.unset(), f"{path} 的顶层应该是对象，实际是 {type(raw).__name__}"

    value = raw.get("working_directory")
    if value is None:
        return WorkingDirectory.unset(), None
    if not isinstance(value, str):
        return WorkingDirectory.unset(), f"{path} 的 working_directory 不是字符串"
    if not value.strip():
        return WorkingDirectory.unset(), None

    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        return (
            WorkingDirectory.unset(),
            f"{path} 里的 working_directory 不是绝对路径：{value}",
        )
    return WorkingDirectory(candidate, _state_of(candidate)), None


def load() -> WorkingDirectory:
    """读设置，忽略问题说明（日志里留一条）。"""
    value, problem = load_with_problem()
    if problem is not None:
        logger.warning("设置文件有问题，按「未设置」处理：%s", problem)
    return value


def configured_root() -> Path | None:
    """配过的目录（**不保证还在**）。

    调用方要自己判断 `is_dir()`：文件工具需要在「配了但目录没了」时仍然注册，
    好让每次调用返回一条能照着修的错，而不是让工具凭空消失。
    """
    return load().path


def validate_working_directory(value: str) -> Path:
    """校验并归一化用户提交的目录，返回 `resolve()` 之后的绝对路径。

    校验放在这里而不是 `set_working_directory` 里：路由层需要**先**校验，
    好把「不是绝对路径」「不存在」「是个文件」分别映射成 422 / 404 / 422。
    """
    text = value.strip()
    if not text:
        raise InvalidWorkingDirectory("工作目录不能是空字符串；要清空请提交 null。")
    if "\x00" in text:
        raise InvalidWorkingDirectory("路径里有空字节，不是合法路径。")

    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        raise InvalidWorkingDirectory(
            f"必须是绝对路径：{text}。相对路径会随进程的工作目录漂移，"
            "今天指这里明天指那里，模型会读到不该读的文件。"
        )
    if not candidate.exists():
        raise WorkingDirectoryNotFound(f"目录不存在：{candidate}。请先创建它，或换一个已有的目录。")
    if not candidate.is_dir():
        raise InvalidWorkingDirectory(f"{candidate} 是文件，不是目录。")

    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InvalidWorkingDirectory(f"目录无法解析：{candidate}（{exc}）") from exc
    if not resolved.is_dir():
        raise InvalidWorkingDirectory(f"{resolved} 不是目录。")
    return resolved


def _write(value: str | None) -> None:
    """原子写回整份文件。

    半截 JSON 会让下一次启动读不出设置 —— 而这类故障发生的时间点恰好是
    「刚在界面上选完目录、正要去用」，最难联想到是文件坏了。
    """
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": SETTINGS_VERSION, "working_directory": value}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    # 和 providers 不同，这里不 chmod：没有密钥。
    os.replace(tmp, path)


def workspaces_dir() -> Path:
    """新建工作区的父目录。函数不是常量，测试靠 monkeypatch 它。"""
    return app_data_dir() / WORKSPACES_DIRNAME


def validate_workspace_name(name: str) -> str:
    """校验「新建工作区」的名字，返回清洗后的结果。

    这里必须比 `validate_working_directory` 更严，因为名字是要拼进路径的一段：
    `..`、`/`、`\\`、以及 Windows 上非法的字符都不能进去。否则「新建工作区」
    就变成了「在任意位置创建目录」的接口 —— 那正是沙箱要防的事。
    """
    cleaned = name.strip()
    if not cleaned:
        raise InvalidWorkingDirectory("工作区名字不能是空的。")
    if len(cleaned) > MAX_WORKSPACE_NAME:
        raise InvalidWorkingDirectory(
            f"工作区名字太长了（{len(cleaned)} 个字符），最多 {MAX_WORKSPACE_NAME} 个。"
        )
    if cleaned in (".", ".."):
        raise InvalidWorkingDirectory(f"「{cleaned}」不能用作工作区名字，请换一个。")
    # 路径分隔符与 Windows 保留字符。控制字符（含 \x00）也一并拦掉：
    # 它们既会让目录名在资源管理器里显示成方块，也会让日志难以阅读。
    forbidden = set('/\\:*?"<>|')
    bad = sorted({ch for ch in cleaned if ch in forbidden or ord(ch) < 32})
    if bad:
        shown = "、".join(repr(ch) for ch in bad)
        raise InvalidWorkingDirectory(
            f"工作区名字里不能有这些字符：{shown}。用字母、数字、汉字、空格、- 或 _ 都可以。"
        )
    if cleaned.endswith("."):
        # Windows 上 `foo.` 会被自动改成 `foo`，于是界面上显示的名字和磁盘上的
        # 实际目录名不一致，下一次读取时对不上。
        raise InvalidWorkingDirectory("工作区名字不能以点结尾（Windows 会自动去掉这个点）。")
    return cleaned


def create_workspace(name: str) -> WorkingDirectory:
    """在 `workspaces/` 下新建一个目录并设为工作目录。

    已存在同名目录时**直接复用它**而不是报错：用户点两次「新建」、或者先删除
    了配置但目录还在，这两种情况下他想要的结果都是"用这个目录"，不是"报错"。
    但名字校验失败必须报错 —— 那说明输入真的有问题。
    """
    clean = validate_workspace_name(name)
    target = workspaces_dir() / clean
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InvalidWorkingDirectory(f"建不了工作区 {target}：{exc}") from exc
    _write(str(target.resolve()))
    return load()


def set_working_directory(value: str | None) -> WorkingDirectory:
    """保存工作目录。`None` 表示清空（设置页的「不使用文件工具」）。"""
    if value is None:
        _write(None)
        return load()
    root = validate_working_directory(value)
    _write(str(root))
    return load()


def clear_working_directory() -> WorkingDirectory:
    return set_working_directory(None)


__all__ = [
    "MAX_WORKSPACE_NAME",
    "SETTINGS_VERSION",
    "WORKSPACES_DIRNAME",
    "WorkingDirectory",
    "WorkingDirectoryState",
    "clear_working_directory",
    "configured_root",
    "create_workspace",
    "load",
    "load_with_problem",
    "set_working_directory",
    "settings_path",
    "validate_working_directory",
    "validate_workspace_name",
    "workspaces_dir",
]
