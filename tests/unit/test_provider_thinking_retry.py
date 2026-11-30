"""`thinking` 被上游拒掉时，provider 要摘掉字段重试一次（而不是让整轮失败）。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from lab.core.config import get_settings
from lab.core.errors import ProviderError
from lab.providers.base import LLMRequest
from lab.providers.openai_compat import OpenAICompatProvider


class _FakeResponse:
    """够用就行的 httpx.Response 替身。"""

    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://api.example.com/chat/completions")
            raise httpx.HTTPStatusError(
                f"upstream {self.status_code}",
                request=request,
                response=self,  # type: ignore[arg-type]
            )

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    """第一次 422（不认 thinking），第二次 200 —— 记录每次发出去的请求体。"""

    bodies: list[dict[str, Any]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        return None

    def post(self, url: str, *, headers: Any = None, json: Any = None) -> _FakeResponse:
        type(self).bodies.append(dict(json or {}))
        if len(type(self).bodies) == 1:
            return _FakeResponse(422, {"error": {"message": "unknown field: thinking"}})
        return _FakeResponse(
            200,
            {
                "model": "deepseek-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "好了"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        )


def _provider() -> OpenAICompatProvider:
    return OpenAICompatProvider(
        settings=get_settings(), base_url="https://api.example.com", api_key="sk-test"
    )


def _request(*, thinking: bool | None) -> LLMRequest:
    return LLMRequest(
        messages=[{"role": "user", "content": "hi"}], model="deepseek-flash", thinking=thinking
    )


def test_rejected_thinking_is_dropped_and_the_call_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeClient.bodies = []
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeClient)

    response = _provider().complete(_request(thinking=False))

    assert response.content == "好了"
    assert len(_FakeClient.bodies) == 2
    assert _FakeClient.bodies[0]["thinking"] == {"type": "disabled"}
    assert "thinking" not in _FakeClient.bodies[1]


def test_rejection_is_not_retried_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    """第二次还拒就如实报错，不能无限重试。"""

    class _AlwaysReject(_FakeClient):
        def post(self, url: str, *, headers: Any = None, json: Any = None) -> _FakeResponse:
            type(self).bodies.append(dict(json or {}))
            return _FakeResponse(422, {"error": {"message": "unknown field: thinking"}})

    _AlwaysReject.bodies = []
    monkeypatch.setattr("lab.providers.base.httpx.Client", _AlwaysReject)

    with pytest.raises(ProviderError):
        _provider().complete(_request(thinking=False))

    assert len(_AlwaysReject.bodies) == 2
