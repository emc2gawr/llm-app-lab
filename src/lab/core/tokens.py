"""token 估算：切片预算与上下文压缩共用的口径（默认按字符启发式，可换真 tokenizer）。

两处口径必须一致，否则会出现「预算够却提前压缩」或「以为没超结果超窗」。
"""

from __future__ import annotations

from typing import Protocol

#: 中日韩表意文字：主流 tokenizer 里基本 1 字 1 token。
#: 不含中文标点（。、，！？《》）：它们走「其它」分支不计 token，此简化是有意的。
_CJK_RANGES: tuple[tuple[int, int], ...] = (
    (0x3400, 0x4DBF),  # 扩展 A
    (0x4E00, 0x9FFF),  # 基本区
    (0xF900, 0xFAFF),  # 兼容表意文字
)

#: 英文/拉丁字母每 4 个字符约 1 token（GPT 系列与通义的公开经验值都在 3~4.5 之间）。
_LATIN_CHARS_PER_TOKEN = 4
#: 数字串每 3 个字符约 1 token（切片器的口径；上下文预算用另一组参数，见下）。
_DIGIT_CHARS_PER_TOKEN = 3

#: 上下文预算那条路用的数字费率：2 字符 1 token，比切片器保守
#: （数字密集文本按 3 字符算会低估近三成；切片器的 400 边界已与评测基线绑定，不改）。
CONTEXT_DIGIT_CHARS_PER_TOKEN = 2

#: 上下文预算那条路用的标点费率：每个 ASCII 标点 0.5 token。
#: 旧实现计 0：对英文散文大致成立，对 JSON / 代码系统性低估（实测 JSON 少算 42%、代码 30%）。
CONTEXT_PUNCT_TOKENS_EACH = 0.5


class TokenCounter(Protocol):
    """token 计数器协议。切片器只依赖这个接口，不关心实现是估算还是真 tokenizer。"""

    def __call__(self, text: str) -> int:
        """返回 text 的 token 数（估算也算）。"""
        ...


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)


def _count_latin_run(run: str) -> int:
    return max(1, (len(run) + _LATIN_CHARS_PER_TOKEN - 1) // _LATIN_CHARS_PER_TOKEN)


def _count_digit_run(run: str, chars_per_token: int = _DIGIT_CHARS_PER_TOKEN) -> int:
    return max(1, (len(run) + chars_per_token - 1) // chars_per_token)


def estimate_tokens(
    text: str,
    *,
    punct_tokens_each: float = 0.0,
    digit_chars_per_token: int = _DIGIT_CHARS_PER_TOKEN,
) -> int:
    """启发式估算 token 数：CJK 1 字 1 token、拉丁 4 字符 1 token、数字默认 3 字符 1 token，其它默认不计。

    两个旋钮只给上下文预算用（切片器不传，`chunk_size=400` 边界与已入库向量不受影响）；上下文那条路更保守，JSON/代码会被低估（危险方向）。
    """
    if not text:
        return 0

    # 用 float 累加标点（0.5 不是整数），最后一次性截断；保留小数累加，避免增删一个标点就跳变一格。
    total = 0.0
    latin_run = ""
    digit_run = ""
    punct_run = 0

    def flush() -> None:
        nonlocal total, latin_run, digit_run, punct_run
        if latin_run:
            total += _count_latin_run(latin_run)
            latin_run = ""
        if digit_run:
            total += _count_digit_run(digit_run, digit_chars_per_token)
            digit_run = ""
        if punct_run:
            total += punct_run * punct_tokens_each
            punct_run = 0

    for char in text:
        if _is_cjk(char):
            flush()
            total += 1
        elif char.isdigit():
            if latin_run:
                total += _count_latin_run(latin_run)
                latin_run = ""
            digit_run += char
        elif char.isalpha() and char.isascii():
            if digit_run:
                total += _count_digit_run(digit_run, digit_chars_per_token)
                digit_run = ""
            latin_run += char
        elif punct_tokens_each and char.isascii() and not char.isspace():
            # 只有显式要求计标点时才走这一支；默认参数下与旧实现逐字符等价。
            if latin_run:
                total += _count_latin_run(latin_run)
                latin_run = ""
            if digit_run:
                total += _count_digit_run(digit_run, digit_chars_per_token)
                digit_run = ""
            punct_run += 1
        else:
            flush()
    flush()
    return int(total)


def heuristic_counter(text: str) -> int:
    """`TokenCounter` 的默认实现（就是个函数，协议只要可调用即可）。"""
    return estimate_tokens(text)


__all__ = [
    "TokenCounter",
    "estimate_tokens",
    "heuristic_counter",
    "CONTEXT_DIGIT_CHARS_PER_TOKEN",
    "CONTEXT_PUNCT_TOKENS_EACH",
]
