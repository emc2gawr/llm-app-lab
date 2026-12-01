"""`lab` 版本号；不在 import 时读 distribution 元数据。"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version

#: 源码树直接跑（未安装）时的兜底；用 `0.0.0+unknown` 让「查不到」可见。
_FALLBACK = "0.0.0+unknown"


def get_version() -> str:
    try:
        return _dist_version("lab")
    except PackageNotFoundError:  # pragma: no cover - 只有源码树裸跑才走这里
        return _FALLBACK


def version_string() -> str:
    return f"lab {get_version()}"
