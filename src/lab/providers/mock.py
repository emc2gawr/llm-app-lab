"""MockProvider：不联网的假 provider，用于单测和本地联调。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


class MockProvider(BaseProvider):
    """固定返回一段内容，方便测试上层（retry / fallback / CLI）。"""

    name = "mock"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        content: str = "mock response",
        usage: Usage | None = None,
        name: str | None = None,
        error: Exception | None = None,
    ) -> None:
        super().__init__(settings)
        self._content = content
        self._usage = usage or Usage(prompt_tokens=5, completion_tokens=3)
        self.name = name or "mock"
        self._error = error

    def complete(self, req: LLMRequest) -> LLMResponse:
        """测试用：可以注入一个异常，模拟 provider 故障。"""
        if self._error is not None:
            raise self._error
        return super().complete(req)

    def complete_stream(self, req: LLMRequest) -> Iterator[str]:
        """按字符切块，模拟真实流式输出；同样支持注入异常。"""
        if self._error is not None:
            raise self._error
        yield from self._content

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        return (
            "https://mock.local/v1/chat/completions",
            {"Authorization": "Bearer mock"},
            {"model": req.model, "messages": req.messages, "stream": req.stream},
        )

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        return LLMResponse(
            content=self._content,
            model=req.model,
            provider=self.name,
            usage=self._usage,
            raw=data,
        )
