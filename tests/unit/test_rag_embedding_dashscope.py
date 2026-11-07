"""D5 embedding 客户端：`respx` 打在 HTTP 层，**不发真实请求、不花钱**。

打桩层次很关键：桩打在 HTTP 层而不是把方法替换掉，才能真的断言
"我们发了什么"——模型名、`dimensions`、`encoding_format`、鉴权头、分批大小。
D5 里最容易错、又最难在真机上复现的三件事（分批上限 10、响应顺序、维度不一致）
都在这一层，所以必须验到请求体和响应解析。

退避用注入的假 `sleep`：否则"重试 3 次"的用例要真等 0.5+1=1.5 秒，CI 变慢还变脆。
"""

from __future__ import annotations

import httpx
import pytest
import respx

from lab.core.config import Settings
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.dashscope import DashScopeEmbedder, make_embedder
from lab.rag.embedding.hash import HashEmbedder
from lab.rag.errors import EmbeddingError, EmbeddingNotConfiguredError

_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
_DIM = 4


async def _no_sleep(delay: float) -> None:
    """假的 sleep：记录退避时长但立刻返回。"""
    return None


def _embedder(
    *,
    api_key: str | None = "sk-test-hermetic",
    dim: int = _DIM,
    batch_size: int = 10,
    max_attempts: int = 3,
) -> DashScopeEmbedder:
    """显式参数而不是 **overrides：这样 mypy 能逐个校验类型，也不用写 type: ignore。"""
    return DashScopeEmbedder(
        api_key=api_key,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model="text-embedding-v3",
        dim=dim,
        batch_size=batch_size,
        max_attempts=max_attempts,
        backoff_s=0.0,
        sleep=_no_sleep,
    )


def _body(count: int, *, dim: int = _DIM, reverse: bool = False) -> dict[str, object]:
    indexes = list(range(count))
    if reverse:
        indexes = list(reversed(indexes))
    data = [
        {"object": "embedding", "index": index, "embedding": [float(index)] * dim}
        for index in indexes
    ]
    return {"object": "list", "data": data, "usage": {"total_tokens": count * 3}}


def _settings(**overrides: object) -> Settings:
    payload: dict[str, object] = {
        "LLM_API_KEY": "sk-test-hermetic",
        "EMBEDDING_API_KEY": None,
    }
    payload.update(overrides)
    return Settings.model_validate(payload)


# ----------------------------------------------------------------------
# 正常路径
# ----------------------------------------------------------------------
@respx.mock
async def test_single_batch_returns_vectors_in_order() -> None:
    route = respx.post(_URL).mock(return_value=httpx.Response(200, json=_body(2)))

    vectors = await _embedder().embed(["第一段", "第二段"])

    assert route.call_count == 1
    assert len(vectors) == 2
    assert vectors[0] == [0.0] * _DIM
    assert vectors[1] == [1.0] * _DIM


@respx.mock
async def test_request_carries_model_dimensions_and_auth() -> None:
    route = respx.post(_URL).mock(return_value=httpx.Response(200, json=_body(1)))

    await _embedder().embed(["企业知识库"])

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer sk-test-hermetic"
    payload = json_of(request)
    assert payload["model"] == "text-embedding-v3"
    assert payload["dimensions"] == _DIM
    assert payload["encoding_format"] == "float"
    assert payload["input"] == ["企业知识库"]


@respx.mock
async def test_batches_respect_the_hard_limit_of_ten() -> None:
    def _dynamic(request: httpx.Request) -> httpx.Response:
        """按这一批的 input 条数返回响应：条数对不上会被 count 校验拦住，所以桩要"真实"。"""
        payload = json_of(request)
        inputs = payload["input"]
        assert isinstance(inputs, list)
        return httpx.Response(200, json=_body(len(inputs)))

    route = respx.post(_URL).mock(side_effect=_dynamic)

    texts = [f"第{index}段" for index in range(25)]
    vectors = await _embedder().embed(texts)

    assert len(vectors) == 25
    assert route.call_count == 3
    sizes = []
    for call in route.calls:
        payload = json_of(call.request)
        inputs = payload["input"]
        assert isinstance(inputs, list)
        sizes.append(len(inputs))
    assert sizes == [10, 10, 5]


@respx.mock
async def test_response_order_is_restored_by_index() -> None:
    # 服务端把 data 顺序打乱，但 index 是对的：结果必须按 index 还原。
    respx.post(_URL).mock(return_value=httpx.Response(200, json=_body(3, reverse=True)))

    vectors = await _embedder().embed(["a", "b", "c"])

    assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]


async def test_empty_input_makes_no_request() -> None:
    embedder = _embedder()
    with respx.mock(assert_all_called=False) as router:
        route = router.post(_URL)
        assert await embedder.embed([]) == []
        assert route.call_count == 0
    assert embedder.api_calls == 0


# ----------------------------------------------------------------------
# 配置与重试
# ----------------------------------------------------------------------
async def test_missing_api_key_raises_not_configured() -> None:
    embedder = _embedder(api_key=None)
    with pytest.raises(EmbeddingNotConfiguredError) as exc_info:
        await embedder.embed(["随便"])
    assert "EMBEDDING_API_KEY" in exc_info.value.message


@respx.mock
async def test_rate_limit_is_retried_then_succeeds() -> None:
    route = respx.post(_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": "rate limited"}),
            httpx.Response(200, json=_body(1)),
        ]
    )

    vectors = await _embedder().embed(["重试一次"])

    assert vectors == [[0.0] * _DIM]
    assert route.call_count == 2


@respx.mock
async def test_server_errors_are_retried_until_exhausted() -> None:
    route = respx.post(_URL).mock(return_value=httpx.Response(503, text="upstream down"))
    embedder = _embedder(max_attempts=3)

    with pytest.raises(EmbeddingError) as exc_info:
        await embedder.embed(["一直失败"])

    assert route.call_count == 3
    assert "重试 3 次" in exc_info.value.message


@respx.mock
async def test_unauthorized_is_not_retried() -> None:
    route = respx.post(_URL).mock(
        return_value=httpx.Response(401, json={"error": "invalid api key"})
    )

    with pytest.raises(EmbeddingError) as exc_info:
        await _embedder().embed(["key 错"])

    assert route.call_count == 1
    assert "401" in exc_info.value.message


@respx.mock
async def test_network_error_is_retried() -> None:
    route = respx.post(_URL).mock(
        side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json=_body(1))]
    )

    vectors = await _embedder().embed(["网络抖动"])

    assert vectors == [[0.0] * _DIM]
    assert route.call_count == 2


# ----------------------------------------------------------------------
# 响应畸形
# ----------------------------------------------------------------------
@respx.mock
async def test_dimension_mismatch_is_rejected() -> None:
    respx.post(_URL).mock(return_value=httpx.Response(200, json=_body(1, dim=8)))

    with pytest.raises(EmbeddingError) as exc_info:
        await _embedder().embed(["维度不对"])

    assert "维度不一致" in exc_info.value.message


@respx.mock
async def test_missing_data_is_rejected() -> None:
    respx.post(_URL).mock(return_value=httpx.Response(200, json={"error": "boom"}))

    with pytest.raises(EmbeddingError) as exc_info:
        await _embedder().embed(["x"])

    assert "data" in exc_info.value.message


@respx.mock
async def test_count_mismatch_is_rejected() -> None:
    # 请求了两条，服务端只回一条：必须报错而不是把少的那条悄悄丢掉。
    respx.post(_URL).mock(return_value=httpx.Response(200, json=_body(1)))

    with pytest.raises(EmbeddingError) as exc_info:
        await _embedder().embed(["第一条", "第二条"])

    assert "期望" in exc_info.value.message


def test_batch_size_upper_bound_is_enforced() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        _embedder(batch_size=11)


# ----------------------------------------------------------------------
# 工厂
# ----------------------------------------------------------------------
def test_make_embedder_hash_kind_is_offline() -> None:
    embedder = make_embedder(_settings(), kind="hash")
    assert isinstance(embedder, HashEmbedder)
    assert isinstance(embedder, Embedder)  # 结构化协议：不需要继承


def test_make_embedder_api_kind_is_dashscope() -> None:
    embedder = make_embedder(_settings(), kind="api")
    assert isinstance(embedder, DashScopeEmbedder)
    assert embedder.dim == 1024  # 来自 Settings.embedding_dim 默认值


def test_make_embedder_rejects_unknown_kind() -> None:
    """真正不存在的类型要报错。

    注意：W6-D5 之前这里是拿 `kind="local"` 当代表的 —— 那时 local 还没实现。
    现在它实现了，所以换成 `bogus`。保留这条用例的意义是：**拼错类型名
    不要静默回退到 api**，否则 `EMBEDDING_PROVIDER=loacl` 会悄悄花掉云端额度。
    """
    with pytest.raises(ValueError, match="未知的 embedder"):
        make_embedder(_settings(), kind="bogus")


def test_make_embedder_supports_local() -> None:
    """`EMBEDDING_PROVIDER=local` 必须真的造出本地实现，而不是回退到云端。"""
    from lab.rag.embedding.local import LocalEmbedder

    embedder = make_embedder(_settings(), kind="local")
    assert isinstance(embedder, LocalEmbedder)
    assert embedder.dim == 1024


def json_of(request: httpx.Request) -> dict[str, object]:
    """把请求体解析成 dict（测试里反复用，单独抽出来省得每处都断言类型）。"""
    import json

    payload: object = json.loads(request.content)
    assert isinstance(payload, dict)
    return payload
