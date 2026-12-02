"""请求预算的单元测试：估算口径 + 超窗在本地就拒。"""

from __future__ import annotations

from typing import Any

import pytest

from lab.core.budget import ensure_fits, prompt_tokens, text_tokens
from lab.core.errors import ContextBudgetExceeded


def test_text_tokens_rounds_up() -> None:
    assert text_tokens("") == 0
    assert text_tokens("ab") == 1
    assert text_tokens("abc") == 2


def test_prompt_tokens_counts_role_content_and_overhead() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": None, "tool_calls": []},
    ]

    assert prompt_tokens(messages) == 29


def test_prompt_tokens_handles_multimodal_parts() -> None:
    messages = [{"role": "user", "content": [{"type": "text", "text": "abcd"}, {"type": "image"}]}]

    assert prompt_tokens(messages) == 4 + 2 + 2


def test_ensure_fits_allows_requests_within_budget() -> None:
    ensure_fits(messages=[{"role": "user", "content": "hi"}], max_tokens=10, context_tokens=100)


def test_ensure_fits_rejects_requests_over_budget() -> None:
    with pytest.raises(ContextBudgetExceeded) as captured:
        ensure_fits(
            messages=[{"role": "user", "content": "x" * 100}],
            max_tokens=50,
            context_tokens=40,
        )

    assert "50" in (captured.value.detail or "")
    assert captured.value.code == "context_budget_exceeded"


def test_ensure_fits_lets_none_max_tokens_through() -> None:
    """`max_tokens=None` 表示交给上游默认，不额外预留。"""
    ensure_fits(messages=[{"role": "user", "content": "hi"}], max_tokens=None, context_tokens=10)
