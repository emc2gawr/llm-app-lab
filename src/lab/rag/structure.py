"""D3：标题层级 → 章节路径，给 D5 的 `chunks.section` 用。

为什么要有"路径"这一层：

    D1 给 `chunks.section` 留的是 `Text`，不是 `heading_id`。因为检索结果里需要的是
    **人能读的面包屑**：回答"这条来自哪一节"时，`第 2 章 货币政策操作 > 2.3 公开市场操作`
    比 `heading:8842` 有用得多。而且它不依赖另一张表，切片被重切也不会断引用。

    保存完整路径而不是只存最近一级标题，是因为切片可能落在"三级标题下"，
    而上层标题决定了它的语境（"2.3 公开市场操作"下面谈的"利率"和"第五章 利率走廊"
    谈的"利率"不是一回事）。

两个刻意的取舍：

- **层级跳跃不补空**：文档从一级直接跳到三级时，路径就是 `A > C`，不插入"未命名"占位。
  补空会制造不存在的结构，反而误导检索。
- **每个块都有归属**：从第一个标题开始，它之后的所有块（含没有标题的附录正文）
  都归到最近的那个标题下；第一个标题之前的块 `path_at` 返回 None
  （`chunks.section` 允许 NULL，封面/目录就是这种）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from lab.rag.types import ParsedDocument

#: 面包屑分隔符。用 ` > ` 而不是 `/`：标题里本身可能有 `/`（`TCP/IP`）。
_SEPARATOR = " > "


@dataclass(frozen=True, slots=True)
class HeadingNode:
    """一个标题，以及它在文档结构里的位置。"""

    level: int
    title: str
    path: str
    page_number: int
    block_number: int


@dataclass(frozen=True, slots=True)
class Outline:
    """整份文档的大纲 + 每个块的章节归属。"""

    nodes: tuple[HeadingNode, ...] = ()
    _paths: Mapping[tuple[int, int], str] = field(default_factory=dict, repr=False)

    def path_at(self, page_number: int, block_number: int) -> str | None:
        """这个块属于哪一节。第一个标题之前的块返回 None。"""
        return self._paths.get((page_number, block_number))

    @property
    def path_count(self) -> int:
        """不同章节路径的数量（不是标题数量：同名标题在不同层级下算两节）。"""
        return len({node.path for node in self.nodes})

    def titles(self) -> tuple[str, ...]:
        """所有标题原文，按出现顺序。"""
        return tuple(node.title for node in self.nodes)

    def paths(self) -> tuple[str, ...]:
        """所有章节路径，按首次出现顺序去重。"""
        seen: dict[str, None] = {}
        for node in self.nodes:
            seen.setdefault(node.path, None)
        return tuple(seen)


def build_outline(document: ParsedDocument) -> Outline:
    """把标题层级折叠成章节路径。

    用一个栈维护"当前路径"：遇到更浅或同级的标题就弹栈，遇到更深的就压栈。
    这是把树形标题展开成线性路径的标准做法，好处是**一次遍历**就能给每个块定归属。
    """
    nodes: list[HeadingNode] = []
    paths: dict[tuple[int, int], str] = {}
    stack: list[HeadingNode] = []
    current: str | None = None

    for page in document.pages:
        for block in page.blocks:
            if block.is_heading:
                title = " ".join(block.text.split())
                if not title:
                    continue
                while stack and stack[-1].level >= block.heading_level:
                    stack.pop()
                path = _SEPARATOR.join([*(node.title for node in stack), title])
                node = HeadingNode(
                    level=block.heading_level,
                    title=title,
                    path=path,
                    page_number=page.page_number,
                    block_number=block.block_number,
                )
                stack.append(node)
                nodes.append(node)
                current = path
            if current is not None:
                paths[(page.page_number, block.block_number)] = current

    return Outline(nodes=tuple(nodes), _paths=paths)
