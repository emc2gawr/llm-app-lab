"""取 `lab` 的版本号，只读元数据不做重活。

**为什么不写在 `lab/__init__.py` 里**：`lab/__init__.py` 是每个 `import lab.xxx`
的第一步，而 `importlib.metadata.version()` 要读一遍 distribution 元数据
（`entry_points`、`METADATA` 文件、`RECORD` 索引）。放在顶层会让
`lab --help` 和 `scripts/build_wheel.sh` 里那句 `python -c "import lab.paths"`
都多付一次磁盘 IO —— 那个文件的头注释已经把「为什么子命令 import 要延后」
写得很清楚了，版本号是同一类东西，只是更小。

`--version` 这条路径只在用户真的敲 `lab --version` 时走一次，多等几毫秒
完全无所谓；反过来，把成本摊到**所有** import 上就不划算了。
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version

#: 元数据查不到时的兜底。**只在从源码树直接跑、且没装成包时会发生**
#: （`python -m lab` / `pytest` 里的 `import lab`）。写死 `0.0.0+unknown`
#: 而不是照抄 pyproject.toml 的版本号：抄一份就多一个会漂移的真源，
#: 而「查不到」这件事本身就该在输出里看得出来。
_FALLBACK = "0.0.0+unknown"


def get_version() -> str:
    """返回 `lab` 的版本号，查不到时返回 `0.0.0+unknown`。"""
    try:
        return _dist_version("lab")
    except PackageNotFoundError:  # pragma: no cover - 只有源码树裸跑才走这里
        return _FALLBACK


def version_string() -> str:
    """`lab --version` 打印的那一行。"""
    return f"lab {get_version()}"
