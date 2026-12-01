"""MockProvider：不联网的假 provider，用于单测和本地联调。"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.providers.base import (
    BaseProvider,
    LLMRequest,
    LLMResponse,
    StreamPiece,
    StreamUsage,
    ToolCall,
    UsageCallback,
)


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
        tool_call_rounds: Sequence[Sequence[ToolCall]] = (),
    ) -> None:
        super().__init__(settings)
        self._content = content
        self._usage = usage or Usage(prompt_tokens=5, completion_tokens=3)
        self.name = name or "mock"
        self._error = error
        # 给了就进入离线脚本模式：前 N 次 complete() 返回这些 tool_calls，之后返回 content。
        # 不能在脚本耗尽后掉回 super().complete()——那条路会真发 HTTP 到 mock.local。
        self._scripted_rounds = [list(round_calls) for round_calls in tool_call_rounds]
        self._scripted_mode = bool(tool_call_rounds)

    def complete(self, req: LLMRequest) -> LLMResponse:
        """测试用：可以注入异常模拟故障；脚本模式下全程直接构造响应、不发网络请求。"""
        if self._error is not None:
            raise self._error
        if self._scripted_mode:
            calls = self._scripted_rounds.pop(0) if self._scripted_rounds else []
            if calls:
                return LLMResponse(
                    content="",
                    model=req.model,
                    provider=self.name,
                    usage=self._usage,
                    tool_calls=list(calls),
                    finish_reason="tool_calls",
                )
            return LLMResponse(
                content=self._content,
                model=req.model,
                provider=self.name,
                usage=self._usage,
                finish_reason="stop",
            )
        return super().complete(req)

    def complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """按字符切块模拟流式；收尾回传固定用量，成本固定为 0。"""
        if self._error is not None:
            raise self._error
        for piece in self._content:
            yield StreamPiece(text=piece)
        if on_usage is not None:
            on_usage(
                StreamUsage(usage=self._usage, model=req.model, provider=self.name, cost_usd=0.0)
            )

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
