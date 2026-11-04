"""D3：把 D2 拍平的表格（TSV）转成 Markdown。

为什么 D2 只拍平、不直接转 Markdown：

    解析器知道"这是个表格"，但不知道"这张表该怎么排版"。
    Excel 导出的公文表格经常有合并单元格、跨页续表、表头重复 —— 这些要在清洗阶段
    结合上下文（上一页有没有同名表头）才能处理。D2 只负责忠实拍平，
    `单元格之间 \\t、行之间 \\n`，是可逆的中间表示。

为什么最终要 Markdown：

    - embedding 模型对"表格结构"的理解很差，但 `| 指标 | 值 |` 这种形式至少保留了
      行列的语义线索，比 `指标 值 缺口 1200` 混成一坨好；
    - D6 的检索调试页要原样展示切片，Markdown 在浏览器里是"可读的"，纯 TSV 不是；
    - W5 如果接 rerank，Markdown 表格能让模型看出"这是行列表"。

已知代价：

- 单行表格会被当成"只有表头"，数据行消失（Markdown 语法要求有分隔行）。
  真实公文里单行表格很少，且 D2 的 `block_kind="table"` 标记还在，
  真要修真值，D6 之前再补一条"单行表格降级为普通文本"的规则。
- 单元格里的换行被压成空格：Markdown 表格里不能有裸换行。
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

    # 参差不齐的行补空单元格：公文表格经常最后一行少一列。
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]

    header, *body = rows
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)
