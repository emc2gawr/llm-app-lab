"""集成层共享夹具：真链路 + 假网络。

这一层的共同前提是「跑真实 LLMClient/FallbackChain/路由，但不许连外网」。
两种假网络手段各有用途，别混用：

- `client_with`：给全栈路由测试用，直接把 MockProvider 的 httpx 出口换掉，
  关注点是「HTTP 路由 -> 依赖注入 -> 响应组装」这条链路；
- `respx`（见 test_http_semantics.py）：给协议测试用，在 httpx transport 层
  拦截，真实 `httpx.Client` 仍然参与，关注点是 429/超时/坏 JSON 的映射。

所以 `_fake_httpx` 刻意不是 autouse：它一 patch 就是全局把 `httpx.Client`
换成假的，respx 那批测试会被连坐、失去意义。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.deps import get_client
from lab.api.main import create_app
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.providers.mock import MockProvider


class _FakeHTTPResponse:
    """`BaseProvider.complete()` 只依赖 `raise_for_status()` 和 `json()`。"""

    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {}


class _FakeHTTPClient:
    """替换 `httpx.Client`，让 MockProvider 不发真实网络请求。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeHTTPClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def post(self, *args: Any, **kwargs: Any) -> _FakeHTTPResponse:
        return _FakeHTTPResponse()


@pytest.fixture
def _fake_httpx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeHTTPClient)


@pytest.fixture
def client_with(_fake_httpx: None) -> Callable[..., TestClient]:
    """工厂夹具：构造完整 App + 真实 LLMClient + MockProvider。

    依赖 `_fake_httpx` 而不是靠 autouse，是为了让「需要假网络」这件事写在
    签名上——忘记加依赖会立刻收到真实网络请求的报错，而不是静默通过。
    """

    def _make(content: str = "mock response") -> TestClient:
        app = create_app()
        llm = LLMClient(
            # 用真实存在的价格键，避免 MockProvider 的 estimate_cost 查不到价格；
            # provider 仍然是 mock，模型名只影响成本计算和响应字段。
            [Deployment(MockProvider(content=content), "deepseek/deepseek-flash")],
            settings=Settings.model_validate({"LLM_API_KEY": "sk-test"}),
        )
        app.dependency_overrides[get_client] = lambda: llm
        return TestClient(app)

    return _make
