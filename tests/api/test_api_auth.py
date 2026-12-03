"""W6.5：可选 `API_TOKEN` 鉴权的 HTTP 契约。

三种状态必须同时成立，缺一个都算回归：

1. **未配置 = 零行为变化**：不配 `API_TOKEN` 时所有接口和以前一模一样，不需要任何头。
   这是"老用户升级后什么都不用改"的保证，也是这个功能能默认关闭的唯一理由。
2. **配置后受保护接口全都要拦**：漏一个就等于给那条路由留了后门。
3. **配置后 `/`、`/app`、`/healthz`、`/metrics` 必须仍然放行**：容器 HEALTHCHECK 打
   `/healthz`，Prometheus 抓 `/metrics`，浏览器直接开 `/` —— 任何一个被 401 掉，
   故障表现都是"服务起不来"，而根因只是"鉴权写太宽"。

为什么用 `monkeypatch.setenv` + `get_settings.cache_clear()` 而不是造一个新 `Settings`：
`get_settings()` 是 `lru_cache` 的，`require_token` 走的就是这个单例。
不改环境变量就换不出新配置，不 clear 缓存则新环境变量读不到 —— 两个都要做。
每个用例结束前必须再 clear 一次（见 autouse fixture），否则环境污染会让后面的用例
莫名其妙地开始要求带 token。

断言顺序也有讲究：401 必须**先于**业务依赖生效。`/v1/search` 的 `SessionDep` 会去连数据库，
如果鉴权排在它后面，这个测试会因为连不上库而报别的错——那说明顺序错了，
而不是"鉴权对了"。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.core.config import get_settings

_TOKEN = "s3cr3t-token"

#: 任何合法 uuid 都行——鉴权必须在业务依赖之前拦下来，所以这个 id 永远不会
#: 真的被拿去查库。写死一个常量而不是 uuid4()：断言里能看出「同一个 id」。
_ANY_UUID = "11111111-2222-3333-4444-555555555555"

#: 所有受保护的入口。新增受保护接口时必须加到这里，否则这条用例白测。
_PROTECTED = [
    ("POST", "/v1/chat/completions"),
    ("POST", "/v1/extract"),
    ("POST", "/v1/documents"),
    ("GET", "/v1/search?q=hello"),
    ("GET", "/v1/index-info"),
    ("POST", "/v1/ask"),
    ("GET", "/admin/usage"),
    ("GET", "/admin/resilience"),
    # W8-B3：设置页里的「向量与精排」。GET 会回显当前在用的 provider/model
    # （等于暴露部署形态），PUT/DELETE 能直接把检索换成另一个模型 —— 都要拦。
    ("GET", "/admin/settings/rag"),
    ("PUT", "/admin/settings/rag"),
    ("DELETE", "/admin/settings/rag"),
    ("POST", "/admin/settings/rag/models:discover"),
    # 重灌会按当前配置把整库向量重算一遍：不是只读操作，必须带令牌。
    ("GET", "/admin/settings/rag/reindex"),
    ("POST", "/admin/settings/rag/reindex"),
    ("POST", "/admin/settings/rag/reindex/cancel"),
    # W8-B3：草稿态发现。它会把用户填的 URL 与密钥发出去，不拦等于给匿名用户
    # 一个可以打任意 http 地址的代理。
    ("POST", "/admin/providers/models:discover"),
    # W6.5 补 3：对话页落库的 5 个入口。对话内容比用量数字敏感得多，
    # 漏挂 token 就是「谁都能读走别人的聊天记录」。
    ("GET", "/v1/chat/conversations"),
    ("GET", f"/v1/chat/conversations/{_ANY_UUID}"),
    ("PUT", f"/v1/chat/conversations/{_ANY_UUID}"),
    ("PATCH", f"/v1/chat/conversations/{_ANY_UUID}"),
    ("DELETE", f"/v1/chat/conversations/{_ANY_UUID}"),
    # W9-D：审计。记录里是"谁在什么时候动了哪个文件"，比用量数字敏感得多；
    # 而且它是只读接口，漏挂令牌等于把整份操作史公开。
    ("GET", "/admin/audit"),
    ("GET", "/admin/audit/stats"),
]

#: 明确**不**保护的入口。理由写在 `src/lab/api/auth.py` 的 docstring 里。
_OPEN = ["/", "/healthz", "/metrics"]


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    """每个用例前后都清一次 `get_settings` 缓存，避免环境变量泄漏到下一个用例。"""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client() -> TestClient:
    """只建 app；鉴权和放行两条路径都不该需要真的连上游或数据库。"""
    return TestClient(create_app(web_dist=None), raise_server_exceptions=False)


def test_no_token_configured_means_no_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置 `API_TOKEN` 时，受保护接口不需要任何头就能进到业务逻辑。

    只挑纯内存的 `/admin/usage` 断言 200：它不依赖数据库/上游，能证明"请求确实进去了"，
    又不会把一个鉴权用例变成集成测试。
    """
    monkeypatch.setenv("API_TOKEN", "")
    get_settings.cache_clear()

    client = _client()

    response = client.get("/admin/usage")

    assert response.status_code == 200
    assert "requests" in response.json()


def test_missing_token_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置了 token 之后，不带头的受保护请求全部 401。"""
    monkeypatch.setenv("API_TOKEN", _TOKEN)
    get_settings.cache_clear()

    client = _client()

    for method, path in _PROTECTED:
        response = client.request(method, path)
        assert response.status_code == 401, f"{method} {path} 没有拦住"
        body = response.json()
        assert body["error"]["code"] == "unauthorized"
        # request_id 要带上：用户截图里的错误能直接对上服务端日志。
        assert body["error"]["request_id"]


def test_wrong_token_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """头的值不对，和完全不带头一样拒绝。"""
    monkeypatch.setenv("API_TOKEN", _TOKEN)
    get_settings.cache_clear()

    client = _client()
    response = client.get("/admin/usage", headers={"X-API-Token": _TOKEN + "x"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_correct_token_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """带对了 token 就能正常进业务逻辑。"""
    monkeypatch.setenv("API_TOKEN", _TOKEN)
    get_settings.cache_clear()

    client = _client()
    response = client.get("/admin/usage", headers={"X-API-Token": _TOKEN})

    assert response.status_code == 200
    assert "requests" in response.json()


def test_open_endpoints_stay_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """`/`、`/healthz`、`/metrics` 即使配置了 token 也必须匿名可访问。

    `/` 是 302 到 `/app/`（前端产物可能没构建，所以不能再跟随跳转断言 200）；
    其余两条必须是 200。
    """
    monkeypatch.setenv("API_TOKEN", _TOKEN)
    get_settings.cache_clear()

    client = _client()

    for path in _OPEN:
        response = client.get(path, follow_redirects=False)
        assert response.status_code != 401, f"{path} 被鉴权误伤"
        if path == "/":
            assert response.status_code == 302
            assert response.headers["location"] == "/app/"
        else:
            assert response.status_code == 200
