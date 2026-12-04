"""W2-D1：API 测试（FastAPI TestClient，不联网、不花钱）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.config import get_settings
from lab.core.cost import Usage
from lab.core.errors import ProviderError
from lab.core.usage import UsageLedger
from lab.providers.base import LLMResponse


class _FakeClient:
    """鸭子类型假客户端：只实现端点用到的 `default_model` / `complete`。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(
        self,
        *,
        response: LLMResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self._response = response
        self._error = error
        self.last_messages: list[dict[str, str]] | None = None
        self.last_model: str | None = None
        #: 端点把 `thinking` 传下来了没有（None = 没表态）。
        self.last_thinking: bool | None = None

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> LLMResponse:
        assert isinstance(prompt, list)
        self.last_messages = prompt
        self.last_model = model
        self.last_thinking = thinking
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def _fake_response() -> LLMResponse:
    return LLMResponse(
        content="你好！",
        model="deepseek-flash",
        provider="deepseek",
        usage=Usage(prompt_tokens=5, completion_tokens=2),
        cost_usd=0.000012,
    )


def _client_with(fake: _FakeClient, ledger: UsageLedger | None = None) -> TestClient:
    """每次创建独立的 app，并用 dependency_overrides 换掉真客户端和账本。"""
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: (
        ledger if ledger is not None else UsageLedger()
    )
    return TestClient(app)


def test_healthz() -> None:
    """健康检查返回 200 + 固定的服务标识。"""
    client = TestClient(create_app())

    resp = client.get("/healthz")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "llm-app-lab"
    assert body["version"] == "0.4.0"


def test_healthz_reports_whether_token_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`auth_required` 跟着 `API_TOKEN` 走 —— 前端靠它决定要不要显示令牌输入框。

    配了却回 false：用户 401 之后在界面上找不到任何地方填令牌。
    没配却回 true：界面上多一个填了也不影响任何请求的输入框。
    """
    monkeypatch.setenv("API_TOKEN", "secret-token")
    get_settings.cache_clear()
    try:
        assert TestClient(create_app()).get("/healthz").json()["auth_required"] is True
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()

    assert TestClient(create_app()).get("/healthz").json()["auth_required"] is False


def test_thinking_flag_reaches_the_client() -> None:
    """`thinking` 必须是「原样往下传」：不传 = None，传 false = False。"""
    fake = _FakeClient(response=_fake_response())
    client = _client_with(fake)

    client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}]},
    )
    assert fake.last_thinking is None

    fake.last_thinking = None
    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}], "thinking": False},
    )
    assert resp.status_code == 200
    assert fake.last_thinking is False


def test_chat_completions_success() -> None:
    """成功路径：输入消息透传给 LLMClient，响应包装成 OpenAI 格式。"""
    fake = _FakeClient(response=_fake_response())
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}]},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "deepseek-flash"
    assert body["provider"] == "deepseek"
    assert body["choices"] == [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "你好！"},
            "finish_reason": "stop",
        }
    ]
    assert body["usage"] == {
        "prompt_tokens": 5,
        "completion_tokens": 2,
        "total_tokens": 7,
        "cost_usd": 0.000012,
    }
    assert body["id"].startswith("req-")
    assert body["id"] == resp.headers["X-Request-ID"]
    assert fake.last_messages == [{"role": "user", "content": "你好"}]


def test_admin_usage_after_chat_completion() -> None:
    """一次成功请求后，账本里应出现对应的 token、成本和 request_id。"""
    fake = _FakeClient(response=_fake_response())
    ledger = UsageLedger()
    client = _client_with(fake, ledger)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}]},
    )
    usage = client.get("/admin/usage").json()

    assert resp.status_code == 200
    assert usage["requests"] == 1
    assert usage["prompt_tokens"] == 5
    assert usage["completion_tokens"] == 2
    assert usage["total_tokens"] == 7
    assert usage["cost_usd"] == 0.000012
    assert usage["by_model"]["deepseek-flash"]["requests"] == 1
    assert usage["recent"][0]["request_id"] == resp.headers["X-Request-ID"]
    assert usage["recent"][0]["route"] == "/v1/chat/completions"


def test_chat_completions_validation_error() -> None:
    """参数错误：空 messages 被 Pydantic 拦下，返回统一 422 错误体。"""
    client = _client_with(_FakeClient(response=_fake_response()))

    resp = client.post("/v1/chat/completions", json={"messages": []})

    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "invalid_request"
    assert body["error"]["message"] == "请求参数校验失败"
    assert body["error"]["request_id"] == resp.headers["X-Request-ID"]


def test_chat_completions_unexpected_error_returns_internal_error() -> None:
    """未预期异常：兜底成 500 internal_error，不泄露堆栈细节。"""
    fake = _FakeClient(error=RuntimeError("boom-secret"))
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    # 兜底处理器会先发 500，再把异常重新抛给服务器日志；测试里关闭
    # `raise_server_exceptions` 才能看到客户端实际收到的响应。
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(
        "/v1/chat/completions",
        headers={"X-Request-ID": "trace-500"},
        json={"messages": [{"role": "user", "content": "你好"}]},
    )

    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["message"] == "服务内部错误"
    assert body["error"]["request_id"] == "trace-500"
    assert "boom-secret" not in resp.text


def test_chat_completions_provider_error() -> None:
    """上游错误：ProviderError 被映射成 502，而不是 500。"""
    fake = _FakeClient(error=ProviderError("上游不可用"))
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}]},
    )

    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["message"] == "上游不可用"


def test_nonstreaming_chat_runs_sync_client_off_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    fake = _FakeClient(response=_fake_response())
    original = fake.complete

    def checked_complete(*args: object, **kwargs: object) -> LLMResponse:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return original([{"role": "user", "content": "你好"}])

    monkeypatch.setattr(fake, "complete", checked_complete)
    response = _client_with(fake).post(
        "/v1/chat/completions", json={"messages": [{"role": "user", "content": "你好"}]}
    )
    assert response.status_code == 200
