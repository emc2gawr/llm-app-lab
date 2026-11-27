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
- 误差**不是**「±15% 那么窄的一条带子」。拿真上游的 `usage.prompt_tokens` 标定
  下来，它是随文本形态摆开的一段：中文散文会被高估 1.4 倍（安全方向），而代码
  和 JSON 会被低估到 0.70x / 0.58x（危险方向）。这个偏差是有意接受的，因为它只影响
  「切多长」和「什么时候压」，不影响「切在哪」，更不影响正确性 —— 压早了只是多花
  一次摘要调用，压晚了由「撞到超窗再压」那条路兜底。

  但两个使用方的容忍度不一样：切片器只要单位一致、排序不错就行，边界一动
  已入库的向量就得重灌；上下文预算漏算的代价是一个失败的上游往返，而 agent
  的上下文里绝大多数是工具返回的 JSON 和代码 —— 正好是偏乐观的那一侧。所以
  `estimate_tokens` 把两个费率做成**可选参数**，默认值保持切片器的老口径，
  上下文那条路（`lab.agent.compaction`）显式传入标定后的 `CONTEXT_*` 常量。
  标的实测表在 `lab.agent.compaction.estimate_message_tokens` 的 docstring 里。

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
#: 数字串每 3 个字符约 1 token（切片器的口径；上下文预算用另一组参数，见下）。
_DIGIT_CHARS_PER_TOKEN = 3

#: 上下文预算那条路用的数字费率：2 字符 1 token。
#:
#: 比切片器更保守，因为实测下来「数字密集」的文本按 3 字符算会低估近三成
#: （日志、时间戳、ID 列）。切片器那边不改，是因为 `chunk_size=400` 的边界
#: 已经和评测基线绑在一起了。
CONTEXT_DIGIT_CHARS_PER_TOKEN = 2

#: 上下文预算那条路用的标点费率：每个 ASCII 标点 0.5 token。
#:
#: 旧实现把 ASCII 标点一律计 0，注释里写的理由是「BPE 会把它并进相邻词」。
#: 这对英文散文大致成立，对 JSON 与代码不成立 —— 实测 JSON 少算 42%、
#: 代码少算 30%（见 `lab.agent.compaction.estimate_message_tokens` 的说明）。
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
    """启发式估算 token 数。

    规则（刻意的简单，可解释优先）：
    1. CJK 字符：1 字 1 token；
    2. 连续拉丁字母：4 字符 1 token（向上取整，避免一个词算成 0）；
    3. 连续数字：默认 3 字符 1 token；
    4. 其它（空白、ASCII 标点）：默认不单独计 token —— 它们在 BPE 里通常并进相邻词。

    ## 两个旋钮：为什么默认值不动

    `punct_tokens_each` 与 `digit_chars_per_token` 是给**上下文预算**留的口子
    （见 `lab.agent.compaction`）。切片器的调用方不传它们，拿到的还是原来的
    口径 —— `chunk_size=400` 的边界、已经入库的向量、评测基线都不会被牵动。

    为什么必须留这个口子：旧规则对英文散文误差不大（标点确实常被并进词），
    但对 JSON 与代码是**系统性低估**。实测同一个上游、同样的样本：

    - 英文叙述：估算 1547 / 实测 1168 → 1.32x（偏保守，多压，安全）；
    - 代码：估算 4321 / 实测 6157 → 0.70x（**偏乐观，漏压，会撞 400**）；
    - JSON：估算 2657 / 实测 4575 → 0.58x（同上，最差）。

    偏差与 ASCII 标点占比强相关（JSON 30%、代码 13%），所以补的就是标点这一项。
    """
    if not text:
        return 0

    # 用 float 累加标点（0.5 不是整数），最后一次性截断。刻意保留小数累加而不是
    # 每两个标点折一个 token：截断点不同会让「同一段文本增删一个标点」跳变一格。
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
