"""用户设置（目前只有「工作目录」一项）：`data/settings.json`，JSON 明文、原子写、坏文件降级。

用 settings.json 而不是 `.env`：运行期设置改完下一个请求生效，回滚语义不同；不 chmod 0600（没有密钥）。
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
#: 名字用英文 `workspaces`：它会出现在工具结果与模型拼出的路径里。
WORKSPACES_DIRNAME: Final[str] = "workspaces"

#: 新建工作区时名字的长度上限。定成一个明确的值而不是靠文件系统报错。
MAX_WORKSPACE_NAME: Final[int] = 64

#: 工作目录的三种状态。
WorkingDirectoryState = Literal["unset", "ok", "missing"]


def settings_path() -> Path:
    """运行期数据目录下的 `settings.json`；保持函数形式，测试靠 monkeypatch 它指向 tmp_path。"""
    return app_data_dir() / "settings.json"


@dataclass(frozen=True)
class WorkingDirectory:
    """工作目录当前值 + 状态（path/state 分开：路径存在不等于目录存在）。

    `to_public()` 就是设置页 GET 的响应体，前端靠 `state` 区分未设置 / 正常 / 目录已丢失。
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
    """读设置；返回 (值, 问题说明)，问题说明只给设置页看。

    读不出来按「未设置」处理但把问题带出去：静默跳过的话，症状和「从来没配过」一样，没法排查。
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
    """配过的目录（**不保证还在**）；调用方自己判断 `is_dir()`：目录没了时工具仍要注册。"""
    return load().path


def validate_working_directory(value: str) -> Path:
    """校验并归一化用户提交的目录，返回 `resolve()` 后的绝对路径。

    校验放在这里好让路由把「不是绝对路径 / 不存在 / 是个文件」分别映射成 422 / 404 / 422。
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
    """原子写回整份文件：半截 JSON 会让下一次启动读不出设置。"""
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
    """校验「新建工作区」名字：它要拼进路径，`..`、分隔符、Windows 非法字符都必须拦掉，
    否则这个接口就成了「在任意位置创建目录」—— 正是沙箱要防的事。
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
    # 路径分隔符与 Windows 保留字符；控制字符一并拦掉（目录名会显示成方块，日志也难读）。
    forbidden = set('/\\:*?"<>|')
    bad = sorted({ch for ch in cleaned if ch in forbidden or ord(ch) < 32})
    if bad:
        shown = "、".join(repr(ch) for ch in bad)
        raise InvalidWorkingDirectory(
            f"工作区名字里不能有这些字符：{shown}。用字母、数字、汉字、空格、- 或 _ 都可以。"
        )
    if cleaned.endswith("."):
        # Windows 上 `foo.` 会被自动改成 `foo`，界面显示的名字和磁盘目录对不上。
        raise InvalidWorkingDirectory("工作区名字不能以点结尾（Windows 会自动去掉这个点）。")
    return cleaned


def create_workspace(name: str) -> WorkingDirectory:
    """在 `workspaces/` 下新建一个目录并设为工作目录。

    已存在同名目录时**直接复用它**：点两次「新建」或配置删了目录还在，用户要的都是「用这个目录」。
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
