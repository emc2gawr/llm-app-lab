"""把 D2 拍平的表格（单元格以制表符、行以换行分隔）转成 Markdown。
单行表格会只剩表头（Markdown 需要分隔行）；单元格内换行压成空格，表格里不能有裸换行。
"""

from __future__ import annotations


def _escape_cell(cell: str) -> str:
    """转义会破坏表格语法的字符：`|` 和换行。"""
    return " ".join(cell.replace("|", "\\|").split())


def tsv_to_markdown(text: str) -> str:
    """把 `单元格\\t单元格` / 行换行 的拍平表格转成 Markdown。空输入返回空串。"""
    rows: list[list[str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        rows.append([_escape_cell(cell) for cell in line.split("\t")])
    if not rows:
        return ""

    # 参差行补空单元格：公文表格最后一行常少一列。
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]

    header, *body = rows
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)
