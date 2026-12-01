"""标题层级 → 章节路径，写进 `chunks.section`。

存完整面包屑（`A > B > C`）而不是最近一级标题：上层标题决定语境。层级跳跃不补占位，
第一个标题之前的块 `path_at` 返回 None（封面/目录允许 NULL）。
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
        """不同章节路径的数量。"""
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

    栈维护当前路径：遇更浅或同级的标题弹栈，遇更深的压栈，一次遍历给每个块定归属。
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
