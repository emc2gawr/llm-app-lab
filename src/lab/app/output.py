"""终端输出小工具：统一前缀与缩进，刻意不加颜色（旧 conhost / 重定向会乱码）。"""

from __future__ import annotations

import sys

#: 前缀符号：常见几何符号而非 emoji，各等宽字体都能显示。
MARK_OK = "✓"
MARK_FAIL = "✗"
MARK_WARN = "!"
MARK_INFO = "·"
MARK_STEP = "→"

_INDENT_L1 = "  "
_INDENT_L2 = "    "


def head(title: str) -> None:
    """一节的开头，前面空一行。"""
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
    """缩进更深的明细行。"""
    for line in lines:
        print(f"      {line}")


def error(message: str) -> None:
    """致命错误：走 stderr；空行也走 stderr，否则只重定向消息时会留在 stdout。"""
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
