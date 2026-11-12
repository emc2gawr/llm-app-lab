"""W8-A3：终端输出的小工具。

单独一层是为了两件事：

1. **统一前缀**：`✓` / `!` / `·` / `✗` 在四个命令里长得一样，用户扫一眼就能
   区分「成功」和「建议」。
2. **可测**：所有输出都走 `print`，测试用 `capsys` 断言；没有 logger、
   没有颜色代码，所以断言是稳定的字符串匹配。

**刻意不加颜色**。终端里好看，但：① Windows 的旧 conhost 默认不解析 ANSI，
会打出乱码 `←[32m`；② 输出被重定向到文件或管道时颜色代码会污染内容；
③ 测试断言要剥转义序列。收益（好看）和代价不匹配。

`✗` / `!` 刻意用 ASCII 兼容的符号宽度，中英文混排不会错位。
"""

from __future__ import annotations

import sys

#: 前缀符号。这些字符在 Windows Terminal / cmd / 各种等宽字体下都能显示，
#: 不会出现「方框」—— 用的是常见几何符号而不是 emoji。
MARK_OK = "✓"
MARK_FAIL = "✗"
MARK_WARN = "!"
MARK_INFO = "·"
MARK_STEP = "→"

#: 二级缩进。子项比主项多缩进两格，让层级在纯文本里也能看出来。
_INDENT_L1 = "  "
_INDENT_L2 = "    "


def head(title: str) -> None:
    """一节的开头。空行在前，保证和上一节的输出分开。"""
    print()
    print(title)


def ok(message: str, *, level: int = 1) -> None:
    indent = _INDENT_L1 if level == 1 else _INDENT_L2
    print(f"{indent}{MARK_OK} {message}")


def fail(message: str, *, level: int = 1) -> None:
    indent = _INDENT_L1 if level == 1 else _INDENT_L2
    print(f"{indent}{MARK_FAIL} {message}")


def warn(message: str, *, level: int = 1) -> None:
    indent = _INDENT_L1 if level == 1 else _INDENT_L2
    print(f"{indent}{MARK_WARN} {message}")


def info(message: str, *, level: int = 1) -> None:
    indent = _INDENT_L1 if level == 1 else _INDENT_L2
    print(f"{indent}{MARK_INFO} {message}")


def step(message: str) -> None:
    print(f"  {MARK_STEP} {message}")


def detail(lines: list[str]) -> None:
    """跟在一条失败信息后面的建议；缩进比主项更深，视觉上从属于它。"""
    for line in lines:
        print(f"      {line}")


def error(message: str) -> None:
    """致命错误：走 stderr，并且空一行，让它在滚动输出里跳出来。

    **空行也必须走 stderr**。只把消息重定向走（`2>err.log`）是常见用法，
    这时那个空行会留在 stdout 上，用户看到的是「什么都没输出，但结果里多了个空行」。
    """
    print(file=sys.stderr)
    print(f"{MARK_FAIL} {message}", file=sys.stderr)


__all__ = [
    "MARK_FAIL",
    "MARK_INFO",
    "MARK_OK",
    "MARK_STEP",
    "MARK_WARN",
    "detail",
    "error",
    "fail",
    "head",
    "info",
    "ok",
    "step",
    "warn",
]
