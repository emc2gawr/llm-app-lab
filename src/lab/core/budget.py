"""请求预算：发出去之前按上下文窗口算一眼，超了就本地 400，而不是让上游 413/400。

估算故意偏保守（中英混排按 2 字符/token），误拒一次只损失一次重试，漏判要让用户等完整轮超时。
"""

from __future__ import annotations

from typing import Any, Final

from lab.core.errors import ContextBudgetExceeded

#: 字符/token：英文约 4、中文约 1–1.5，混排取 2。宁可早拒，也不要把上游的 400 当业务错误。
CHARS_PER_TOKEN: Final[int] = 2
#: 每条消息的 role/分隔开销（OpenAI 格式约 3–4 token，取 4）。
MESSAGE_OVERHEAD_TOKENS: Final[int] = 4


def chars_to_tokens(chars: int) -> int:
    """按字符数估 token（向上取整）；0 字符为 0。"""
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def text_tokens(text: str) -> int:
    """按字符数估 token；空串为 0。"""
    return chars_to_tokens(len(text))


def _content_chars(content: Any) -> int:
    """消息 content 可能是 str、list（多模态分片）或 None，只数文本部分。"""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(
            len(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return 0


def prompt_tokens(messages: list[dict[str, Any]], *, tools_chars: int = 0) -> int:
    """估算一次请求的 prompt：每条消息的文本 + 固定开销 + 工具定义体积。"""
    total = chars_to_tokens(tools_chars)
    for message in messages:
        total += MESSAGE_OVERHEAD_TOKENS
        total += text_tokens(str(message.get("role", "")))
        total += chars_to_tokens(_content_chars(message.get("content")))
    return total


def ensure_fits(
    *,
    messages: list[dict[str, Any]],
    max_tokens: int | None,
    context_tokens: int,
    tools_chars: int = 0,
) -> None:
    """prompt + 预留回复超过窗口就抛 `ContextBudgetExceeded`（→400）。"""
    used = prompt_tokens(messages, tools_chars=tools_chars) + (max_tokens or 0)
    if used <= context_tokens:
        return
    raise ContextBudgetExceeded(
        "这次请求超过了模型的上下文窗口",
        detail=(
            f"估算需要 {used} tokens（其中回复预留 {max_tokens or 0}），"
            f"窗口只有 {context_tokens}；少带点历史，或调大 MODEL_CONTEXT_TOKENS"
        ),
    )
