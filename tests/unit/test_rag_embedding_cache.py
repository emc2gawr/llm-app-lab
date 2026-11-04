"""缓存与离线 embedder 的单元测试。

这两块都是"纯内存、无网络"的组件，所以测试可以断言到具体数值：
缓存命中率、向量长度、单位化是否成立。它们是 D5 里"省钱"和"可离线验证"的地基。
"""

from __future__ import annotations

import math

import pytest

from lab.rag.embedding.base import Embedder
from lab.rag.embedding.cache import EmbeddingCache, MemoryEmbeddingCache
from lab.rag.embedding.hash import HashEmbedder


# ----------------------------------------------------------------------
# MemoryEmbeddingCache
# ----------------------------------------------------------------------
def test_cache_miss_then_hit() -> None:
    cache = MemoryEmbeddingCache()

    assert cache.get("h1") is None
    cache.put("h1", [0.1, 0.2])
    assert cache.get("h1") == (0.1, 0.2)


def test_cache_counts_hits_and_misses() -> None:
    cache = MemoryEmbeddingCache()
    cache.put("h1", [1.0])

    assert cache.get("h1") is not None
    assert cache.get("missing") is None
    assert (cache.hits, cache.misses) == (1, 1)


def test_cache_copies_input_so_later_mutation_does_not_leak() -> None:
    cache = MemoryEmbeddingCache()
    source = [0.5, 0.5]
    cache.put("h1", source)

    source[0] = 9.0  # 调用方改了自己手里的 list

    stored = cache.get("h1")
    assert stored == (0.5, 0.5)  # 缓存里存的还是原来的值
    assert isinstance(stored, tuple)


def test_cache_len_tracks_unique_keys() -> None:
    cache = MemoryEmbeddingCache()
    cache.put("h1", [1.0])
    cache.put("h1", [2.0])
    assert len(cache) == 1


def test_cache_satisfies_protocol() -> None:
    assert isinstance(MemoryEmbeddingCache(), EmbeddingCache)


# ----------------------------------------------------------------------
# HashEmbedder
# ----------------------------------------------------------------------
async def test_hash_embedder_is_deterministic() -> None:
    embedder = HashEmbedder(dim=8)
    first = await embedder.embed(["企业知识库"])
    second = await embedder.embed(["企业知识库"])
    assert first == second


async def test_hash_embedder_is_unit_length() -> None:
    embedder = HashEmbedder(dim=16)
    [vector] = await embedder.embed(["向量"])
    norm = math.sqrt(sum(value * value for value in vector))
    assert math.isclose(norm, 1.0, rel_tol=1e-9)


async def test_hash_embedder_differs_for_different_texts() -> None:
    embedder = HashEmbedder(dim=16)
    first, second = await embedder.embed(["甲文本", "乙文本"])
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    # 两个几乎正交的随机方向：余弦相似度应该远小于 1（这里用 0.5 当宽松上界）。
    assert dot < 0.5


async def test_hash_embedder_respects_dim() -> None:
    embedder = HashEmbedder(dim=7)
    [vector] = await embedder.embed(["长度"])
    assert len(vector) == 7
    assert embedder.dim == 7


async def test_hash_embedder_reports_zero_api_calls() -> None:
    embedder = HashEmbedder(dim=4)
    await embedder.embed(["a", "b"])
    assert embedder.api_calls == 0


async def test_hash_embedder_handles_empty_input() -> None:
    embedder = HashEmbedder(dim=4)
    assert await embedder.embed([]) == []


def test_hash_embedder_rejects_bad_dim() -> None:
    with pytest.raises(ValueError, match="dim"):
        HashEmbedder(dim=0)


def test_hash_embedder_satisfies_protocol() -> None:
    assert isinstance(HashEmbedder(dim=4), Embedder)
