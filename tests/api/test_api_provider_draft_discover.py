"""`POST /admin/providers/models:discover`（草稿态发现）的测试。

这个端点把**用户还没保存的** URL 与密钥交给服务端去请求一次上游，所以除了
「能通」，更要钉住三道护栏：

1. 只允许 `http` / `https`；
2. 拒绝云元数据地址（把实例凭据发出去是真实存在的事故）；
3. 上游失败返回 `{"models": [], "error": ...}`，不抛 5xx。

同时钉住**故意不拦**的那一条：`127.0.0.1` / 内网段必须放行。这个项目的核心
用法就是连本机的 LM Studio（`127.0.0.1:1234`），拦掉等于把主场景干掉。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import lab.providers.store as store
from lab.api.main import create_app
from lab.api.provider_routes import DraftDiscoverInput
from lab.core.config import get_settings

_URL = "/admin/providers/models:discover"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    target = tmp_path / "data" / "providers.json"
    monkeypatch.setattr(store, "providers_path", lambda: target)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _patch_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    """把端点里的 `httpx.Client` 换成走 MockTransport 的版本，并记下真实请求。"""
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real_client = httpx.Client

    def fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(recording)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("lab.api.provider_routes.httpx.Client", fake_client)
    return seen


def test_discovers_models_from_a_draft_base_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """合法 URL：返回上游 `data[*].id`，非字符串 id 丢弃。"""
    seen = _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"data": [{"id": "qwen2.5-7b"}, {"id": 42}, {"not-an-id": True}]},
        ),
    )

    response = client.post(
        _URL,
        json={
            "base_url": "http://127.0.0.1:1234/v1",
            "protocol": "openai-chat",
            "api_key": "sk-draft-only",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"models": ["qwen2.5-7b"], "error": None}
    assert str(seen[0].url) == "http://127.0.0.1:1234/v1/models"
    # 草稿密钥只用在这一发上，请求头里带出去，不进任何存储。
    assert seen[0].headers["Authorization"] == "Bearer sk-draft-only"


def test_localhost_is_allowed_because_that_is_the_main_use_case(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`127.0.0.1` / `localhost` / 内网段必须放行 —— 拦掉就把主场景干掉。"""
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))

    for base_url in (
        "http://127.0.0.1:1234/v1",
        "http://localhost:1234/v1",
        "http://192.168.1.10:11434/v1",
        "http://10.0.0.5:8000/v1",
    ):
        response = client.post(_URL, json={"base_url": base_url})

        assert response.status_code == 200, base_url
        assert response.json() == {"models": [], "error": None}


def test_missing_api_key_sends_a_placeholder_bearer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没给密钥时也要能问 —— LM Studio 不校验，但很多网关要求非空 Authorization。"""
    seen = _patch_transport(
        monkeypatch, lambda request: httpx.Response(200, json={"data": [{"id": "m"}]})
    )

    client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert seen[0].headers["Authorization"] == "Bearer not-required"


def test_trailing_slash_in_the_base_url_is_normalised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))

    client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1/"})

    assert str(seen[0].url) == "http://127.0.0.1:1234/v1/models"


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://example.com/v1",
        "file:///etc/passwd",
        "gopher://example.com/v1",
        "//example.com/v1",
        "not a url",
        "",
    ],
)
def test_rejects_non_http_schemes(client: TestClient, base_url: str) -> None:
    """非 http/https → 422 `invalid_request`（不是「连不上」这种模糊错误）。"""
    response = client.post(_URL, json={"base_url": base_url})

    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "invalid_request"


@pytest.mark.parametrize(
    "base_url",
    ["http://0.0.0.0:1234/v1", "http://[::]:1234/v1", "http://:1234/v1"],
)
def test_rejects_unusable_hosts(client: TestClient, base_url: str) -> None:
    """`0.0.0.0` / `::` / 空 host 不是「本机」，是「所有网卡」或没写。"""
    response = client.post(_URL, json={"base_url": base_url})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "base_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.169.254",
        "http://[fd00:ec2::254]/latest/meta-data/",
        # 十进制与十六进制写法也要挡住 —— 解析成同一台机器的写法不止一种。
        "http://2852039166/",
        "http://0xA9FEA9FE/",
    ],
)
def test_rejects_cloud_metadata_addresses(client: TestClient, base_url: str) -> None:
    """云元数据地址 → 422。这是这个端点唯一真正要防的东西。"""
    response = client.post(_URL, json={"base_url": base_url})

    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "invalid_request"
    assert "元数据" in body["message"]


def test_rejects_an_unknown_protocol(client: TestClient) -> None:
    response = client.post(
        _URL, json={"base_url": "http://127.0.0.1:1234/v1", "protocol": "anthropic"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_upstream_status_error_is_reported_not_raised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_transport(monkeypatch, lambda request: httpx.Response(500))

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    assert response.json() == {"models": [], "error": "上游返回 500"}


def test_connection_error_is_reported_not_raised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _patch_transport(monkeypatch, boom)

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    body = response.json()
    assert body["models"] == []
    assert "连不上该地址" in body["error"]


def test_non_json_response_is_reported(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, text="<html>hi</html>"))

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    assert response.json()["error"] == "上游返回的不是 JSON"


def test_missing_data_array_is_reported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"object": "list"}))

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    assert response.json()["error"] == "上游 /models 响应里没有 data 数组"


def test_oversized_response_is_rejected_before_parsing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """响应体上限：不要为了填一个下拉框把几百 MB 读进内存。"""
    _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(200, content=b'{"data": []}' + b" " * 2_000_000),
    )

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    assert response.json()["models"] == []
    assert response.json()["error"] is not None


def test_model_list_is_capped(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    many = {"data": [{"id": f"model-{index}"} for index in range(store.MAX_MODELS + 50)]}
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, json=many))

    body = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"}).json()

    assert len(body["models"]) == store.MAX_MODELS


def test_redirects_are_not_followed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """`follow_redirects=False`：302 到内网/元数据地址的绕过路径必须堵住。"""
    handlers_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        handlers_seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/"})

    _patch_transport(monkeypatch, handler)

    response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert response.status_code == 200
    assert response.json()["models"] == []
    assert handlers_seen == ["http://127.0.0.1:1234/v1/models"], "跟了重定向"


def test_proxy_settings_are_ignored(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """`trust_env=False`：WSL 里的 `http_proxy` 会把发往 127.0.0.1 的请求也劫走。"""
    seen = _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7897")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7897")

    client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})

    assert str(seen[0].url) == "http://127.0.0.1:1234/v1/models"


def test_draft_input_does_not_leak_the_key_into_the_response(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """响应里不能回显密钥（`DiscoverResponse` 只有 models / error）。"""
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))

    body = client.post(
        _URL,
        json={"base_url": "http://127.0.0.1:1234/v1", "api_key": "sk-super-secret"},
    ).json()

    assert set(body) == {"models", "error"}
    assert "sk-super-secret" not in json_dumps(body)


def json_dumps(value: Any) -> str:
    import json

    return json.dumps(value)


def test_nothing_is_written_to_the_provider_store(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """草稿发现**不落盘**：跑完 `providers.json` 还是不存在。"""
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))

    client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1", "api_key": "sk-draft"})

    assert store.providers_path().exists() is False


def test_draft_input_defaults_the_protocol() -> None:
    """`protocol` 缺省是 `openai-chat`（前端不传时也不能 422）。"""
    parsed = DraftDiscoverInput.model_validate({"base_url": "http://127.0.0.1:1234/v1"})

    assert parsed.protocol == "openai-chat"
    assert parsed.api_key is None


def test_endpoint_requires_a_token_when_one_is_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()

    try:
        response = client.post(_URL, json={"base_url": "http://127.0.0.1:1234/v1"})
        assert response.status_code == 401
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_anthropic_draft_discovery_uses_v1_models_and_api_key_header(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anthropic 的发现请求走 `/v1/models` + `x-api-key` + 版本头。

    发成 `Authorization: Bearer` 会被上游当成没带凭据（401），界面上看起来像
    「密钥填错了」—— 这条测试就是防止再退回去。
    """
    seen = _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"data": [{"id": "claude-sonnet-4-5"}, {"id": "claude-haiku-4-5"}]},
        ),
    )

    response = client.post(
        _URL,
        json={
            "base_url": "https://api.anthropic.com",
            "protocol": "anthropic-messages",
            "api_key": "sk-ant-draft",
        },
    )

    assert response.status_code == 200
    assert response.json()["models"] == ["claude-sonnet-4-5", "claude-haiku-4-5"]
    assert seen[0].url.path == "/v1/models"
    assert seen[0].headers["x-api-key"] == "sk-ant-draft"
    assert seen[0].headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in {name.lower() for name in seen[0].headers}


def test_anthropic_draft_base_url_with_v1_suffix_is_not_doubled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用户照 OpenAI 那边的直觉填 `.../v1`，不能拼成 `/v1/v1/models`。"""
    seen = _patch_transport(
        monkeypatch, lambda request: httpx.Response(200, json={"data": [{"id": "claude"}]})
    )

    client.post(
        _URL,
        json={
            "base_url": "https://gw.example/v1",
            "protocol": "anthropic-messages",
            "api_key": "sk-ant",
        },
    )

    assert seen[0].url.path == "/v1/models"
