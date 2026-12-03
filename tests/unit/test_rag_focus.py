"""focus_hits：按文档聚拢命中，按分数选片段并补相邻切片。"""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from lab.rag.focus import focus_hits
from lab.rag.hybrid import HybridHit

DOC_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
DOC_B = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _hit(document_id: uuid.UUID, *, chunk_index: int, score: float, page: int = 1) -> HybridHit:
    return HybridHit(
        chunk_id=chunk_index + (0 if document_id == DOC_A else 1000),
        document_id=document_id,
        filename="a.docx" if document_id == DOC_A else "b.docx",
        doc_type="docx",
        page=page,
        section=None,
        kind="text",
        content=f"chunk-{chunk_index}",
        score=score,
        chunk_index=chunk_index,
    )


def test_keeps_only_the_top_document() -> None:
    hits = [
        _hit(DOC_A, chunk_index=0, score=0.9),
        _hit(DOC_A, chunk_index=1, score=0.85),
        _hit(DOC_B, chunk_index=5, score=0.95),
    ]

    focused = focus_hits(hits, max_docs=1, max_chunks=4)

    assert [hit.document_id for hit in focused] == [DOC_B]
    assert [hit.chunk_index for hit in focused] == [5]


def test_top_chunks_come_out_in_reading_order() -> None:
    hits = [
        _hit(DOC_A, chunk_index=4, score=0.9),
        _hit(DOC_A, chunk_index=5, score=0.7),
        _hit(DOC_A, chunk_index=3, score=0.6),
    ]

    focused = focus_hits(hits, max_docs=1, max_chunks=4)

    assert [hit.chunk_index for hit in focused] == [3, 4, 5]


def test_adjacent_chunks_are_added_around_selected_hits() -> None:
    hits = [
        _hit(DOC_A, chunk_index=4, score=0.2),
        _hit(DOC_A, chunk_index=5, score=0.9),
        _hit(DOC_A, chunk_index=6, score=0.1),
        _hit(DOC_A, chunk_index=9, score=0.5),
    ]

    focused = focus_hits(hits, max_docs=1, max_chunks=3)

    assert [hit.chunk_index for hit in focused] == [5, 6, 9]


def test_budget_is_shared_between_documents() -> None:
    hits = [
        _hit(DOC_A, chunk_index=0, score=0.9),
        _hit(DOC_A, chunk_index=1, score=0.1),
        _hit(DOC_A, chunk_index=2, score=0.1),
        _hit(DOC_B, chunk_index=7, score=0.8),
    ]

    focused = focus_hits(hits, max_docs=2, max_chunks=4)

    assert [hit.document_id for hit in focused] == [DOC_A, DOC_A, DOC_B]
    assert [hit.chunk_index for hit in focused] == [0, 1, 7]


def test_hits_without_chunk_index_are_all_kept() -> None:
    first = _hit(DOC_A, chunk_index=0, score=0.9)
    second = replace(first, chunk_id=1, score=0.8)

    focused = focus_hits([first, second], max_docs=1, max_chunks=4)

    assert [hit.chunk_id for hit in focused] == [0, 1]


def test_empty_hits_stay_empty() -> None:
    assert focus_hits([]) == []


def test_rejects_non_positive_limits() -> None:
    with pytest.raises(ValueError):
        focus_hits([_hit(DOC_A, chunk_index=1, score=0.5)], max_docs=0)
    with pytest.raises(ValueError):
        focus_hits([_hit(DOC_A, chunk_index=1, score=0.5)], max_chunks=0)
