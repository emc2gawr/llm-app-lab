"""索引编排里那两个纯函数：向量计划与文件哈希。

为什么单独测：`index_document` 要连数据库、要打网络，很难在单测里跑；
但它"哪些文本需要花钱算、哪些能复用"的判断全在 `plan_embeddings` 里，
这一层错了会**悄悄多花钱**（重复 embedding 同一段文本），而结果看起来完全正常。
所以把它提成纯函数、单独断言。
"""

from __future__ import annotations

from pathlib import Path

from lab.rag.indexing import EmbeddingPlan, file_content_hash, plan_embeddings


# ----------------------------------------------------------------------
# plan_embeddings
# ----------------------------------------------------------------------
def test_plan_dedupes_repeated_hashes_and_keeps_first_order() -> None:
    plan = plan_embeddings(["b", "a", "b", "c", "a"], known={})

    assert plan.to_embed == ("b", "a", "c")
    assert plan.reused == {}
    assert plan.total == 3


def test_plan_reuses_known_vectors_and_keeps_them_out_of_to_embed() -> None:
    known = {"a": (1.0, 2.0)}

    plan = plan_embeddings(["a", "b"], known=known)

    assert plan.to_embed == ("b",)
    assert plan.reused == {"a": (1.0, 2.0)}


def test_plan_total_is_distinct_count_not_input_length() -> None:
    plan = plan_embeddings(["x", "x", "x"], known={})

    assert plan.total == 1
    assert plan.to_embed == ("x",)


def test_plan_with_everything_known_embeds_nothing() -> None:
    known = {"a": (0.1,), "b": (0.2,)}

    plan = plan_embeddings(["a", "b", "a"], known=known)

    assert plan.to_embed == ()
    assert set(plan.reused) == {"a", "b"}


def test_plan_on_empty_input_is_empty() -> None:
    plan = plan_embeddings([], known={})

    assert plan == EmbeddingPlan(to_embed=(), reused={})
    assert plan.total == 0


def test_plan_does_not_mutate_inputs() -> None:
    hashes = ["a", "b"]
    known = {"a": (1.0,)}

    plan_embeddings(hashes, known=known)

    assert hashes == ["a", "b"]
    assert known == {"a": (1.0,)}


# ----------------------------------------------------------------------
# file_content_hash
# ----------------------------------------------------------------------
def test_file_content_hash_is_stable_for_same_bytes(tmp_path: Path) -> None:
    first = tmp_path / "a.bin"
    second = tmp_path / "b.bin"
    first.write_bytes(b"same-content")
    second.write_bytes(b"same-content")

    assert file_content_hash(first) == file_content_hash(second)


def test_file_content_hash_differs_for_different_bytes(tmp_path: Path) -> None:
    first = tmp_path / "a.bin"
    second = tmp_path / "b.bin"
    first.write_bytes(b"alpha")
    second.write_bytes(b"beta")

    assert file_content_hash(first) != file_content_hash(second)


def test_file_content_hash_handles_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")

    digest = file_content_hash(empty)

    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")


def test_file_content_hash_matches_hashlib_for_large_file(tmp_path: Path) -> None:
    # 分块读（file_digest）必须和一次性读的结果一致：大文件不能读进内存，但哈希不能变。
    import hashlib

    payload = b"x" * (2 * 1024 * 1024 + 7)
    target = tmp_path / "big.bin"
    target.write_bytes(payload)

    assert file_content_hash(target) == hashlib.sha256(payload).hexdigest()
