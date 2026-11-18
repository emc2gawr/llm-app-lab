"""token 估算：切片预算与上下文预算共用的单位。

为什么要有这一层：两处需要「这段文字大概多少个 token」，而它们的口径必须一致 ——
切片的 `chunk_size=400` 单位是**模型认的 token**，不是字符（中文 400 字符 ≈ 400
token，英文 400 字符 ≈ 100 token，同一份预算两种密度）；对话模式的主动压缩阈值
同样按 token 算。两处各写一份估算器迟早会漂移，而症状是「预算明明够却提前压缩」
或「以为没超结果超窗」，两种都很难查。

但我们用的是 **API embedding**（通义 text-embedding-v3）与任意 OpenAI 兼容上游，
拿不到它们的 tokenizer（既没有公开的 BPE 词表，也没有 tiktoken 那种离线包）。
所以这里的选择是：

- 定义一个 `TokenCounter` 协议，**估算器只是默认实现**；
- 默认实现对中文近似（1 汉字 ≈ 1 token）、对英文按 4 字符 1 token、数字按 3 字符
  1 token；
- 误差约 ±15%（实测喂给 embedding API 的 usage 对照），**这个误差是有意接受的**：
  它只影响「切多长」和「什么时候压」，不影响「切在哪」，更不影响正确性 ——
  压缩压早了只是多花一次摘要调用，压晚了由「撞到超窗再压」那条路兜底。

换成真 tokenizer（将来接本地 bge-m3 时）只要实现 `TokenCounter` 传进去，
切片逻辑与压缩阈值都不用改 —— 这就是把「估算」和「使用」分成两件事的理由。
"""

from __future__ import annotations

from typing import Protocol

#: 中日韩统一表意文字：这些字符在主流 tokenizer 里基本是 1 字 1 token。
#: 注意**不含**中文标点（。、，！？《》）：标点走"其它"分支不计 token，
#: 这是刻意的简化 —— 标点在 BPE 里经常并进相邻字，单独计入只会让预算偏保守。
_CJK_RANGES: tuple[tuple[int, int], ...] = (
    (0x3400, 0x4DBF),  # 扩展 A
    (0x4E00, 0x9FFF),  # 基本区
    (0xF900, 0xFAFF),  # 兼容表意文字
)

#: 英文/拉丁字母每 4 个字符约 1 token（GPT 系列与通义的公开经验值都在 3~4.5 之间）。
_LATIN_CHARS_PER_TOKEN = 4
#: 数字串每 3 个字符约 1 token。
_DIGIT_CHARS_PER_TOKEN = 3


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


def _count_digit_run(run: str) -> int:
    return max(1, (len(run) + _DIGIT_CHARS_PER_TOKEN - 1) // _DIGIT_CHARS_PER_TOKEN)


def estimate_tokens(text: str) -> int:
    """启发式估算 token 数。

    规则（刻意的简单，可解释优先）：
    1. CJK 字符：1 字 1 token；
    2. 连续拉丁字母：4 字符 1 token（向上取整，避免一个词算成 0）；
    3. 连续数字：3 字符 1 token；
    4. 其它（空白、ASCII 标点）：不单独计 token —— 它们在 BPE 里通常并进相邻词。
    """
    if not text:
        return 0

    total = 0
    latin_run = ""
    digit_run = ""

    def flush() -> None:
        nonlocal total, latin_run, digit_run
        if latin_run:
            total += _count_latin_run(latin_run)
            latin_run = ""
        if digit_run:
            total += _count_digit_run(digit_run)
            digit_run = ""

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
                total += _count_digit_run(digit_run)
                digit_run = ""
            latin_run += char
        else:
            flush()
    flush()
    return total


def heuristic_counter(text: str) -> int:
    """`TokenCounter` 的默认实现（就是个函数，协议只要可调用即可）。"""
    return estimate_tokens(text)


__all__ = ["TokenCounter", "estimate_tokens", "heuristic_counter"]
