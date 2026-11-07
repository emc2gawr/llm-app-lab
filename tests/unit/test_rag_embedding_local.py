"""W6-D5：本地 embedding 实现的单测（不依赖真实 LM Studio）。"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from lab.rag.embedding.local import LocalEmbedder
from lab.rag.errors import EmbeddingError


async def _no_sleep(_delay: float) -> None:
    """测试里不真的等退避。"""


class TestLocalEmbedderAgainstFakeTransport:
    """本地 embedder 的响应解析与错误分支（不碰真实 LM Studio）。"""

    @staticmethod
    def _build(handler: Callable[[httpx.Request], httpx.Response]) -> LocalEmbedder:
        return LocalEmbedder(
            base_url="http://127.0.0.1:1234/v1",
            model="text-embedding-qwen3-embedding-0.6b",
            dim=4,
            batch_size=4,
            max_attempts=2,
            backoff_s=0.0,
            sleep=_no_sleep,
            transport=httpx.MockTransport(handler),
        )

    async def test_vectors_are_restored_by_index(self) -> None:
        """服务端把 data 顺序打乱，必须按 index 还原，否则向量与文本错位。"""

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            texts = payload["input"]
            # 故意倒序返回
            data = [
                {"index": index, "embedding": [float(index), 0.0, 0.0, 1.0]}
                for index in reversed(range(len(texts)))
            ]
            return httpx.Response(200, json={"data": data})

        embedder = self._build(handler)
        vectors = await embedder.embed(["a", "b", "c"])
        assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]

    async def test_dimension_mismatch_is_reported_with_both_numbers(self) -> None:
        """维度不一致必须在解析时就报错，错误信息带 配置值 / 实际值。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

        embedder = self._build(handler)
        with pytest.raises(EmbeddingError, match="EMBEDDING_DIM=4"):
            await embedder.embed(["a"])
        with pytest.raises(EmbeddingError, match="返回 2"):
            await embedder.embed(["a"])

    async def test_batches_by_configured_size_and_counts_calls(self) -> None:
        """10 条文本 + batch_size=4 应调 3 次（4+4+2）。"""
        seen: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            texts = json.loads(request.content)["input"]
            seen.append(len(texts))
            data = [
                {"index": index, "embedding": [0.1, 0.1, 0.1, 0.1]} for index in range(len(texts))
            ]
            return httpx.Response(200, json={"data": data})

        embedder = self._build(handler)
        vectors = await embedder.embed([f"t{index}" for index in range(10)])
        assert len(vectors) == 10
        assert seen == [4, 4, 2]
        assert embedder.api_calls == 3

    async def test_no_dimensions_field_is_sent(self) -> None:
        """LM Studio 忽略 dimensions，传了只会误导；请求体里不该出现这个键。"""
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured.update(json.loads(request.content))
            return httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}]}
            )

        embedder = self._build(handler)
        await embedder.embed(["a"])
        assert "dimensions" not in captured
        assert captured["model"] == "text-embedding-qwen3-embedding-0.6b"

    async def test_retryable_status_is_retried_then_succeeds(self) -> None:
        """500 值得重试：第一次 500、第二次 200。"""
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(500, text="model loading")
            return httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0, 0.0]}]}
            )

        embedder = self._build(handler)
        vectors = await embedder.embed(["a"])
        assert len(vectors) == 1
        assert calls["n"] == 2

    async def test_client_error_is_not_retried(self) -> None:
        """400 重试一百次也是错的，立刻失败。"""
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(400, text="bad request")

        embedder = self._build(handler)
        with pytest.raises(EmbeddingError, match="HTTP 400"):
            await embedder.embed(["a"])
        assert calls["n"] == 1

    async def test_short_and_long_responses_are_rejected(self) -> None:
        """条数对不上说明请求被截断或改写，继续用会错位。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}]}
            )

        embedder = self._build(handler)
        with pytest.raises(EmbeddingError, match="返回了 1 条，期望 3 条"):
            await embedder.embed(["a", "b", "c"])
