"""W4-D3：表格 TSV → Markdown（纯函数）。"""

from __future__ import annotations

from lab.rag.cleaning.tables import tsv_to_markdown


def test_two_by_two_table_becomes_markdown() -> None:
    # D2 给的拍平文本：单元格之间 \t，行之间 \n。
    assert tsv_to_markdown("指标\t值\n缺口\t1200") == (
        "| 指标 | 值 |\n| --- | --- |\n| 缺口 | 1200 |"
    )


def test_pipe_inside_cell_is_escaped() -> None:
    # `|` 不转义会把表格结构断开，Markdown 渲染出一堆空列。
    markdown = tsv_to_markdown("a|b\tc")
    assert "a\\|b" in markdown


def test_ragged_rows_are_padded() -> None:
    # 公文表格最后一行少一列很常见，补空单元格而不是让行长短不齐。
    markdown = tsv_to_markdown("a\tb\tc\n1\t2")
    assert markdown.splitlines()[-1] == "| 1 | 2 |  |"


def test_empty_rows_are_skipped() -> None:
    markdown = tsv_to_markdown("a\tb\n\n1\t2\n")
    assert len(markdown.splitlines()) == 3


def test_empty_text_returns_empty_string() -> None:
    assert tsv_to_markdown("") == ""
    assert tsv_to_markdown("\n  \n") == ""


def test_single_row_table_degrades_to_header_only() -> None:
    # 已知代价，写成测试免得以后有人以为这是 bug：
    # Markdown 语法要求有分隔行，单行表格只能退化成"只有表头"。
    markdown = tsv_to_markdown("只有一行")
    assert markdown == "| 只有一行 |\n| --- |"
