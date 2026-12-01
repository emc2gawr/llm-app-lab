"""清洗主流程：解析器输出 → 可切片的干净文档。
四步顺序不可换：去页眉页脚页码（先做，否则会与正文首行粘连）→ 表格 TSV→Markdown → 合并硬换行
（只对 `text` 块，`notes` 每条换行是一个要点）→ 标题层级推断（合并后才认得出跨行标题）。
"""

from __future__ import annotations

from dataclasses import replace

from lab.rag.cleaning.headings import infer_heading_level
from lab.rag.cleaning.layout import strip_headers
from lab.rag.cleaning.report import CleanResult, CleanStats, DroppedBlock
from lab.rag.cleaning.symbols import count_private_use, normalize_symbols
from lab.rag.cleaning.tables import tsv_to_markdown
from lab.rag.cleaning.text import clean_paragraph, normalize_spaces, strip_control_chars
from lab.rag.errors import EmptyTextLayerError
from lab.rag.types import ParsedDocument, ParsedPage, TextBlock


def _clean_block(
    block: TextBlock,
    *,
    merge_lines: bool,
    convert_tables: bool,
    infer_headings: bool,
) -> tuple[TextBlock | None, str, int, int, int]:
    """清洗一个块。

    返回（新块或 None 表示应删掉, 处理类型, 合并行数, 是否推断了标题, 归一的私用区码点数）。
    """
    # 先剥控制字符：NUL 会让 PostgreSQL 的 text 列拒收整行，且肉眼不可见。
    text = strip_control_chars(block.text)
    # 私用区符号（Wingdings 的 ✓/✗）在分支前归一，表格块与正文块都生效。
    symbols = count_private_use(text)
    text = normalize_symbols(text)
    heading_level = block.heading_level
    action = "kept"
    merged = 0
    inferred = 0

    if block.block_kind == "table":
        if convert_tables:
            markdown = tsv_to_markdown(text)
            if markdown:
                text = markdown
                action = "table"
        else:
            text = normalize_spaces(text)
    elif block.block_kind == "notes":
        # 备注里每条换行是一个要点，不合并；只压空白。
        text = normalize_spaces(text)
    elif merge_lines:
        text, merged = clean_paragraph(text)
        if merged:
            action = "merged"
    else:
        text = normalize_spaces(text)

    if not text.strip():
        return None, "empty", merged, inferred, symbols

    if infer_headings and heading_level == 0 and block.block_kind == "text":
        guessed = infer_heading_level(text)
        if guessed:
            heading_level = guessed
            inferred = 1

    return (
        replace(block, text=text, heading_level=heading_level),
        action,
        merged,
        inferred,
        symbols,
    )


def clean_document(
    document: ParsedDocument,
    *,
    drop_headers: bool = True,
    merge_lines: bool = True,
    convert_tables: bool = True,
    infer_headings: bool = True,
) -> CleanResult:
    """清洗一份解析结果，返回干净文档 + 数字 + 被删清单。

    每一页都保留（哪怕清空）：删页会让后续页码整体错位。
    """
    chars_before = document.text_length

    if drop_headers:
        pages, dropped = strip_headers(document)
    else:
        pages, dropped = document.pages, ()

    dropped_list = list(dropped)
    merged_lines = 0
    tables_converted = 0
    headings_inferred = 0
    symbols_normalized = 0
    cleaned_pages: list[ParsedPage] = []

    for page in pages:
        blocks: list[TextBlock] = []
        for block in page.blocks:
            cleaned, action, merged, inferred, symbols = _clean_block(
                block,
                merge_lines=merge_lines,
                convert_tables=convert_tables,
                infer_headings=infer_headings,
            )
            merged_lines += merged
            headings_inferred += inferred
            symbols_normalized += symbols
            if action == "table":
                tables_converted += 1
            if cleaned is None:
                dropped_list.append(
                    DroppedBlock(
                        page_number=page.page_number,
                        block_number=block.block_number,
                        text=" ".join(block.text.split())[:80],
                        reason="empty_after_clean",
                    )
                )
                continue
            blocks.append(cleaned)
        cleaned_pages.append(replace(page, blocks=tuple(blocks)))

    cleaned_document = replace(document, pages=tuple(cleaned_pages))
    if not cleaned_document.text.strip():
        raise EmptyTextLayerError(
            "清洗后没有正文：页眉页脚被删完之后只剩空白",
            detail="检查解析结果；或先用 drop_headers=False 跑一遍看原始文本",
        )

    stats = CleanStats(
        chars_before=chars_before,
        chars_after=cleaned_document.text_length,
        dropped_blocks=len(dropped_list),
        merged_lines=merged_lines,
        tables_converted=tables_converted,
        headings_inferred=headings_inferred,
        symbols_normalized=symbols_normalized,
    )
    return CleanResult(document=cleaned_document, stats=stats, dropped=tuple(dropped_list))
