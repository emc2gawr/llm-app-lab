"""W1-D5：llm-cli 测试（用假的 LLMClient，不联网）。"""

from __future__ import annotations

from typing import Any

import pytest

from lab import cli
from lab.core.cost import Usage
from lab.core.errors import ProviderError
from lab.providers.base import LLMResponse


class _FakeClient:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.last_prompt: str | None = None
        self.last_kwargs: dict[str, Any] = {}

    def complete(self, prompt: str, **kwargs: Any) -> LLMResponse:
        self.last_prompt = prompt
        self.last_kwargs = kwargs
        if self.error is not None:
            raise self.error
        return LLMResponse(
            content="这是回答",
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=2, completion_tokens=3),
            cost_usd=1e-5,
            latency_ms=12,
        )

    def summary(self) -> str:
        return "calls=1 total_cost=$0.000010"


def test_chat_prints_content_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeClient()
    monkeypatch.setattr(cli, "_build_client", lambda model: fake)

    exit_code = cli.main(["chat", "你好", "呀"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.strip() == "这是回答"
    assert "tokens=5" in captured.err
    assert "cost=$0.000010" in captured.err
    assert "calls=1" in captured.err
    assert fake.last_prompt == "你好 呀"
    assert fake.last_kwargs == {"temperature": 0.7, "max_tokens": None}


def test_chat_passes_options(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeClient()
    captured_model: dict[str, str | None] = {}

    def build(model: str | None) -> _FakeClient:
        captured_model["model"] = model
        return fake

    monkeypatch.setattr(cli, "_build_client", build)

    assert (
        cli.main(
            [
                "chat",
                "hi",
                "--model",
                "deepseek/deepseek-flash",
                "--temperature",
                "0.3",
                "--max-tokens",
                "200",
            ]
        )
        == 0
    )
    assert captured_model["model"] == "deepseek/deepseek-flash"
    assert fake.last_kwargs == {"temperature": 0.3, "max_tokens": 200}


def test_chat_error_returns_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeClient(error=ProviderError("上游挂了"))
    monkeypatch.setattr(cli, "_build_client", lambda model: fake)

    exit_code = cli.main(["chat", "hi"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "出错了" in captured.err
    assert "上游挂了" in captured.err
