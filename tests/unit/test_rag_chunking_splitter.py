"""切片器的单元测试。

这里的断言分三类，对应 D4 的三条硬要求：
1. **标题驱动**：标题处必开新切片，且 `section` 从标题算起；
2. **语义边界 + 重叠**：`size` 处才重叠，标题处不重叠；
3. **表格独立**：表格整块不切，超预算也不切，只打 `oversized` 标记。

计数器统一用 `len`（按字符数），这样 `chunk_size=10` 就是"10 个字符"，
断言可以精确写出来 —— 用真估算器的话，测试会变成在测估算器而不是测切片。
"""

from __future__ import annotations

import pytest

from lab.rag.chunking import chunk_document
from lab.rag.chunking.types import ChunkDraft
from lab.rag.errors import EmptyTextLayerError
from lab.rag.types import BlockKind, ParsedDocument, ParsedPage, TextBlock


def _chars(text: str) -> int:
    """计数器：一个字符 1 token。用字符当预算，断言可以精确写出来。"""
    return len(text)


def _block(
    text: str,
    number: int,
    *,
    heading: int = 0,
    kind: BlockKind = "text",
) -> TextBlock:
    return TextBlock(
        text=text,
        bbox=(0.0, 0.0, 100.0, 10.0),
        block_number=number,
        heading_level=heading,
        block_kind=kind,
    )


def _page(number: int, blocks: list[TextBlock]) -> ParsedPage:
    return ParsedPage(page_number=number, width=595.0, height=842.0, blocks=tuple(blocks))


def _doc(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(source_name="demo.pdf", doc_type="pdf", pages=tuple(pages))


def _chunk(doc: ParsedDocument, *, size: int, gap: int = 0) -> list[ChunkDraft]:
    return chunk_document(doc, chunk_size=size, overlap=gap, counter=_chars)


def test_heading_starts_a_new_chunk() -> None:
    doc = _doc(
        _page(
            1,
            [
                _block("正文句子甲。", 0),
                _block("第一章 总则", 1, heading=1),
                _block("正文句子乙。", 2),
            ],
        )
    )
    drafts = _chunk(doc, size=20)
    assert [draft.content for draft in drafts] == ["正文句子甲。", "第一章 总则\n正文句子乙。"]
    assert drafts[0].section is None
    assert drafts[1].section == "第一章 总则"


def test_section_propagates_to_later_chunks() -> None:
    doc = _doc(
        _page(
            1,
            [
                _block("第一章 总则", 0, heading=1),
                _block("第一句。", 1),
                _block("第二句。", 2),
                _block("第三句。", 3),
            ],
        )
    )
    drafts = _chunk(doc, size=9)
    assert len(drafts) >= 3
    assert all(draft.section == "第一章 总则" for draft in drafts)


def test_nested_headings_build_a_path() -> None:
    doc = _doc(
        _page(
            1,
            [
                _block("第三章 货币政策", 0, heading=1),
                _block("3.1 公开市场操作", 1, heading=2),
                _block("本节讲逆回购。", 2),
            ],
        )
    )
    drafts = _chunk(doc, size=50)
    assert drafts[-1].heading_path == ("第三章 货币政策", "3.1 公开市场操作")
    assert drafts[-1].section == "第三章 货币政策 > 3.1 公开市场操作"


def test_size_split_keeps_each_chunk_within_budget() -> None:
    doc = _doc(_page(1, [_block("甲甲甲甲甲。", 0) for _ in range(6)]))
    drafts = _chunk(doc, size=10)
    # 每句 6 字符，10 的预算只放得下一句
    assert all(draft.token_count <= 10 for draft in drafts)
    assert len(drafts) == 6


def test_overlap_carries_tail_into_next_chunk() -> None:
    doc = _doc(
        _page(1, [_block("甲甲甲甲。", 0), _block("乙乙乙乙。", 1), _block("丙丙丙丙。", 2)])
    )
    drafts = _chunk(doc, size=12, gap=6)
    assert len(drafts) == 2
    assert drafts[0].content == "甲甲甲甲。\n乙乙乙乙。"
    # 第二个切片带着上一片的最后一句，避免边界把上下文切断
    assert drafts[1].content == "乙乙乙乙。\n丙丙丙丙。"


def test_no_overlap_across_heading_boundary() -> None:
    doc = _doc(
        _page(
            1,
            [
                _block("甲甲甲甲。", 0),
                _block("乙乙乙乙。", 1),
                _block("第二章", 2, heading=1),
                _block("丙丙丙丙。", 3),
            ],
        )
    )
    drafts = _chunk(doc, size=8, gap=4)
    heading_chunk = next(draft for draft in drafts if draft.content.startswith("第二章"))
    # 重叠不能把上一节的尾巴带进新章节，否则 section 字段就在说谎
    assert heading_chunk.content == "第二章\n丙丙丙丙。"


def test_table_is_standalone_and_never_split() -> None:
    table_text = "指标\t值\n" + "\n".join(f"行{i}\t{i}" for i in range(20))
    doc = _doc(
        _page(
            1,
            [
                _block("表格前的正文。", 0),
                _block(table_text, 1, kind="table"),
                _block("表格后的正文。", 2),
            ],
        )
    )
    drafts = _chunk(doc, size=10)
    tables = [draft for draft in drafts if draft.kind == "table"]
    assert len(tables) == 1
    assert tables[0].content == table_text  # 一个字都没丢
    assert tables[0].oversized is True  # 超预算但不切，必须留标记
    assert [draft.kind for draft in drafts] == ["text", "table", "text"]


def test_speaker_notes_are_standalone() -> None:
    doc = _doc(
        _page(
            1,
            [_block("正文。", 0), _block("要点一\n要点二", 1, kind="notes")],
        )
    )
    drafts = _chunk(doc, size=100)
    assert [draft.kind for draft in drafts] == ["text", "notes"]
    assert drafts[1].content == "要点一\n要点二"


def test_long_single_sentence_is_hard_split() -> None:
    long_sentence = "字" * 30 + "。"  # 31 字符，超过 10 的预算
    doc = _doc(_page(1, [_block(long_sentence, 0)]))
    drafts = _chunk(doc, size=10)
    assert len(drafts) >= 3
    assert all("hard_split" in draft.reasons for draft in drafts)
    assert all(draft.token_count <= 10 for draft in drafts)
    assert "".join(draft.content.replace("\n", "") for draft in drafts) == long_sentence


def test_chunk_index_is_sequential_from_zero() -> None:
    doc = _doc(_page(1, [_block(f"第{i}句。", i) for i in range(5)]))
    drafts = _chunk(doc, size=6)
    assert [draft.chunk_index for draft in drafts] == list(range(len(drafts)))


def test_page_and_page_end_track_cross_page_chunks() -> None:
    doc = _doc(
        _page(1, [_block("第一页的句子。", 0)]),
        _page(2, [_block("第二页的句子。", 1)]),
    )
    drafts = _chunk(doc, size=100)
    assert len(drafts) == 1
    assert drafts[0].page == 1
    assert drafts[0].page_end == 2


def test_content_hash_is_stable_and_distinguishes_content() -> None:
    doc = _doc(_page(1, [_block("甲。", 0), _block("乙。", 1)]))
    first = _chunk(doc, size=3)
    second = _chunk(doc, size=3)
    assert [draft.content_hash for draft in first] == [draft.content_hash for draft in second]
    assert first[0].content_hash != first[1].content_hash


def test_block_numbers_are_recorded_for_traceability() -> None:
    doc = _doc(_page(1, [_block("甲乙丙。", 0), _block("丁戊己。", 1)]))
    drafts = _chunk(doc, size=100)
    assert drafts[0].block_numbers == (0, 1)


def test_same_input_produces_identical_output() -> None:
    doc = _doc(_page(1, [_block("甲乙丙丁戊。", 0), _block("己庚辛壬癸。", 1)]))
    assert [d.content for d in _chunk(doc, size=8, gap=4)] == [
        d.content for d in _chunk(doc, size=8, gap=4)
    ]


def test_overlap_must_be_smaller_than_chunk_size() -> None:
    doc = _doc(_page(1, [_block("甲。", 0)]))
    with pytest.raises(ValueError, match="chunk_overlap"):
        _chunk(doc, size=10, gap=10)


def test_chunk_size_must_be_positive() -> None:
    doc = _doc(_page(1, [_block("甲。", 0)]))
    with pytest.raises(ValueError, match="chunk_size"):
        _chunk(doc, size=0)


def test_negative_overlap_is_rejected() -> None:
    doc = _doc(_page(1, [_block("甲。", 0)]))
    with pytest.raises(ValueError, match="chunk_overlap"):
        _chunk(doc, size=10, gap=-1)


def test_document_without_text_raises_empty_text_layer() -> None:
    doc = _doc(_page(1, []))
    with pytest.raises(EmptyTextLayerError):
        _chunk(doc, size=10)


def test_meta_round_trips_json_safe_fields() -> None:
    doc = _doc(_page(1, [_block("第一章", 0, heading=1), _block("甲。", 1)]))
    draft = _chunk(doc, size=100)[0]
    meta = draft.to_meta()
    assert meta["page_end"] == 1
    assert meta["heading_path"] == ["第一章"]
    assert meta["block_numbers"] == [0, 1]
    assert meta["oversized"] is False
    assert meta["reasons"] == ["end"]
