"""W5-D3：`qwen3-rerank` 客户端的 HTTP 契约测试（全用 `respx` 打桩，不发真请求）。

必测的几条不是"能跑通"，而是这几个容易错的边界：
- 返回的 `index` 是**原始下标**，调用方要能用它回填溯源字段；
- 服务端返回的顺序不保证，客户端必须按分数自己排；
- 下标越界 / 响应畸形要变成本项目的 `RerankError`，而不是 `KeyError` 冒到路由层；
- 没有凭据时抛 `RerankNotConfiguredError`（能指导用户去改 `.env`）。
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from lab.core.config import Settings
from lab.rag.errors import RerankError, RerankNotConfiguredError
from lab.rag.rerank import (
    MAX_CANDIDATES,
    RerankClient,
    rerank_url,
    usage_tokens,
)

_BASE = "https://dashscope.aliyuncs.com/api/v1/services/rerank"
_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"


def _client(*, api_key: str | None = "sk-test-rerank", **overrides: object) -> RerankClient:
    options: dict[str, object] = {
        "api_key": api_key,
        "base_url": _BASE,
        "model": "qwen3-rerank",
        "timeout_s": 10.0,
    }
    options.update(overrides)
    return RerankClient(**options)  # type: ignore[arg-type]


def _payload(results: list[dict[str, object]], *, tokens: int = 42) -> dict[str, object]:
    return {
        "output": {"results": results},
        "usage": {"total_tokens": tokens},
    }


def test_rerank_url_joins_without_double_slash() -> None:
    assert rerank_url(_BASE) == _URL
    assert rerank_url(_BASE + "/") == _URL


@respx.mock
async def test_rerank_returns_sorted_original_indexes() -> None:
    route = respx.post(_URL).mock(
        return_value=httpx.Response(
            200,
            json=_payload(
                [
                    {"index": 0, "relevance_score": 0.1753},
                    {"index": 2, "relevance_score": 0.6438},
                    {"index": 1, "relevance_score": 0.4397},
                ]
            ),
        )
    )
    client = _client()

    pairs = await client.rerank("央行怎么看流动性", ["doc-a", "doc-b", "doc-c"])

    # 服务端未必按分数排好，客户端负责排序；index 是原始下标，必须原样透传
    assert [index for index, _score in pairs] == [2, 1, 0]
    assert pairs[0][1] == pytest.approx(0.6438)
    assert route.called
    assert client.calls == 1
    assert client.tokens == 42


@respx.mock
async def test_rerank_sends_expected_body_and_auth() -> None:
    route = respx.post(_URL).mock(
        return_value=httpx.Response(200, json=_payload([{"index": 0, "relevance_score": 1.0}]))
    )
    client = _client()

    await client.rerank("查询", ["正文"], top_n=1)

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer sk-test-rerank"
    body = json.loads(request.content)
    assert body["model"] == "qwen3-rerank"
    assert body["input"] == {"query": "查询", "documents": ["正文"]}
    assert body["parameters"] == {"top_n": 1, "return_documents": False}


@respx.mock
async def test_rerank_truncates_to_top_n() -> None:
    respx.post(_URL).mock(
        return_value=httpx.Response(
            200,
            json=_payload(
                [
                    {"index": 0, "relevance_score": 0.9},
                    {"index": 1, "relevance_score": 0.5},
                    {"index": 2, "relevance_score": 0.1},
                ]
            ),
        )
    )
    client = _client()

    pairs = await client.rerank("查询", ["a", "b", "c"], top_n=2)

    assert [index for index, _ in pairs] == [0, 1]


@respx.mock
async def test_rerank_empty_documents_does_not_call_api() -> None:
    route = respx.post(_URL).mock(return_value=httpx.Response(200, json=_payload([])))
    client = _client()

    assert await client.rerank("查询", []) == []
    assert not route.called
    assert client.calls == 0


async def test_rerank_requires_api_key() -> None:
    client = _client(api_key=None)

    with pytest.raises(RerankNotConfiguredError) as exc_info:
        await client.rerank("查询", ["正文"])

    assert "RERANK_API_KEY" in str(exc_info.value)


@respx.mock
async def test_rerank_wraps_http_errors() -> None:
    respx.post(_URL).mock(return_value=httpx.Response(500, text="boom"))
    client = _client()

    with pytest.raises(RerankError) as exc_info:
        await client.rerank("查询", ["正文"])

    assert "500" in str(exc_info.value)


@respx.mock
async def test_rerank_wraps_network_errors() -> None:
    respx.post(_URL).mock(side_effect=httpx.ConnectError("no route"))
    client = _client()

    with pytest.raises(RerankError) as exc_info:
        await client.rerank("查询", ["正文"])

    assert "no route" in str(exc_info.value)


@respx.mock
async def test_rerank_rejects_malformed_payload() -> None:
    respx.post(_URL).mock(return_value=httpx.Response(200, json={"output": {}}))
    client = _client()

    with pytest.raises(RerankError) as exc_info:
        await client.rerank("查询", ["正文"])

    assert "results" in str(exc_info.value)


@respx.mock
async def test_rerank_rejects_out_of_range_index() -> None:
    respx.post(_URL).mock(
        return_value=httpx.Response(200, json=_payload([{"index": 5, "relevance_score": 1.0}]))
    )
    client = _client()

    with pytest.raises(RerankError) as exc_info:
        await client.rerank("查询", ["只有一条"])

    assert "越界" in str(exc_info.value)


@respx.mock
async def test_rerank_rejects_too_many_candidates() -> None:
    client = _client()

    with pytest.raises(ValueError):
        await client.rerank("查询", ["x"] * (MAX_CANDIDATES + 1))


async def test_rerank_rejects_non_positive_top_n() -> None:
    client = _client()

    with pytest.raises(ValueError):
        await client.rerank("查询", ["正文"], top_n=0)


@respx.mock
async def test_from_settings_falls_back_to_embedding_key() -> None:
    route = respx.post(_URL).mock(
        return_value=httpx.Response(200, json=_payload([{"index": 0, "relevance_score": 1.0}]))
    )
    settings = Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test-hermetic",
            "EMBEDDING_API_KEY": "sk-emb-fallback",
            "RERANK_API_KEY": None,
        }
    )
    client = RerankClient.from_settings(settings)

    await client.rerank("查询", ["正文"])

    assert route.calls[0].request.headers["authorization"] == "Bearer sk-emb-fallback"


def test_usage_tokens_tolerates_missing_fields() -> None:
    assert usage_tokens({"usage": {"total_tokens": 12}}) == 12
    assert usage_tokens({"usage": {}}) == 0
    assert usage_tokens({"usage": {"total_tokens": "12"}}) == 0
    assert usage_tokens({}) == 0
    assert usage_tokens("not-a-dict") == 0
