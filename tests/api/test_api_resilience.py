"""W3-D6：`/admin/resilience` 暴露熔断器 / 并发闸门 / 超时配置的只读快照。

为什么需要这个接口：`CircuitBreaker.snapshot()` 早就写好了，但 src 里从来没有调用方，
熔断状态等于只活在内存里——`/metrics` 和 `/admin/usage` 都看不见它。
排查「为什么开始 503」时，第一现场就是确认某个 deployment 是不是 open。
"""

from fastapi.testclient import TestClient

from lab.api.deps import get_client
from lab.api.main import create_app
from lab.core.client import LLMClient
from lab.core.router import Deployment
from lab.providers.mock import MockProvider


def _client() -> LLMClient:
    """一个不联网的客户端。

    W12 之后 `LLMClient.from_env()` 没了（模型只来自 providers.json，测试环境里
    是空的），所以这里直接塞一个 mock 部署 —— 这份文件只关心熔断快照，不关心
    哪家 provider。
    """
    return LLMClient([Deployment(MockProvider(), "mock/m1")])


def _app_with(client: LLMClient) -> TestClient:
    """把真实客户端（不联网）注入 app，避免用例之间共用 lru_cache 的单例。"""
    app = create_app()
    app.dependency_overrides[get_client] = lambda: client
    return TestClient(app)


def test_admin_resilience_shape() -> None:
    """刚启动时：没有熔断记录、没有在飞请求，超时配置与 Settings 一致。"""
    client = _client()

    response = _app_with(client).get("/admin/resilience")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"circuit_breakers", "concurrency", "timeouts"}
    assert body["circuit_breakers"] == {}
    assert body["concurrency"]["max_concurrency"] >= 1
    assert body["concurrency"]["in_flight"] == 0
    assert body["timeouts"]["connect_s"] > 0
    assert body["timeouts"]["read_s"] > 0


def test_admin_resilience_reflects_open_breaker() -> None:
    """连续失败到阈值后，快照必须能看见 open——否则这个接口没有存在意义。"""
    client = _client()
    key = client.deployments[0].key
    for _ in range(client.cooldown.failure_threshold):
        client.cooldown.record_failure(key)

    body = _app_with(client).get("/admin/resilience").json()

    assert body["circuit_breakers"] == {key: "open"}
