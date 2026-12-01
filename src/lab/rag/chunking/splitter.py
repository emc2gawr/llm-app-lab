"""切片器：标题驱动 + 语义边界 + 重叠。

标题开新切片且不带重叠（跨节重叠会让 `section` 字段说谎）；表格/备注整块独立、不可切开；
overlap 只在同一小节内、句末相邻 unit 上携带。
"""

from __future__ import annotations

from dataclasses import dataclass

from lab.core.config import get_settings
from lab.rag.chunking.split import hard_split, split_paragraphs, split_sentences
from lab.rag.chunking.tokens import TokenCounter, heuristic_counter
from lab.rag.chunking.types import ChunkDraft, content_hash
from lab.rag.errors import EmptyTextLayerError
from lab.rag.types import BlockKind, ParsedDocument

#: 切分原因，写进 ChunkDraft.reasons。
REASON_HEADING = "heading"
REASON_SIZE = "size"
REASON_TABLE = "table"
REASON_NOTES = "notes"
REASON_HARD_SPLIT = "hard_split"
REASON_END = "end"


@dataclass(frozen=True, slots=True)
class _Unit:
    """切片的最小不可分单元：一个标题、一句话、或一整个表格块。"""

    text: str
    page: int
    kind: BlockKind
    block_number: int
    heading_path: tuple[str, ...]
    is_heading: bool = False


@dataclass(frozen=True, slots=True)
class _Planned:
    """打包结果：一组 unit + 切分原因。"""

    units: tuple[_Unit, ...]
    reason: str


def _build_units(document: ParsedDocument) -> list[_Unit]:
    """把 ParsedDocument 摊平成 unit 序列，同时维护标题路径栈。"""
    units: list[_Unit] = []
    stack: list[tuple[int, str]] = []

    for page in document.pages:
        for block in page.blocks:
            text = block.text.strip()
            if not text:
                continue

            if block.heading_level > 0:
                while stack and stack[-1][0] >= block.heading_level:
                    stack.pop()
                stack.append((block.heading_level, text))
                units.append(
                    _Unit(
                        text=text,
                        page=page.page_number,
                        kind=block.block_kind,
                        block_number=block.block_number,
                        heading_path=tuple(title for _, title in stack),
                        is_heading=True,
                    )
                )
                continue

            heading_path = tuple(title for _, title in stack)
            if block.block_kind != "text":
                # 表格 / 备注：整块作为一个 unit，不拆。
                units.append(
                    _Unit(
                        text=text,
                        page=page.page_number,
                        kind=block.block_kind,
                        block_number=block.block_number,
                        heading_path=heading_path,
                    )
                )
                continue

            for paragraph in split_paragraphs(text):
                for sentence in split_sentences(paragraph):
                    units.append(
                        _Unit(
                            text=sentence,
                            page=page.page_number,
                            kind="text",
                            block_number=block.block_number,
                            heading_path=heading_path,
                        )
                    )
    return units


class _Packer:
    """贪心打包 + 重叠。"""

    def __init__(self, *, chunk_size: int, overlap: int, counter: TokenCounter) -> None:
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.counter = counter
        self.planned: list[_Planned] = []
        self._units: list[_Unit] = []
        self._tokens = 0

    # -- 内部工具 ---------------------------------------------------------
    def _tail_within_overlap(self) -> tuple[list[_Unit], int]:
        """从当前缓冲区尾部取若干 unit，总 token 不超过 overlap。"""
        if self.overlap <= 0:
            return [], 0
        tail: list[_Unit] = []
        total = 0
        for unit in reversed(self._units):
            cost = self.counter(unit.text)
            if total + cost > self.overlap:
                break
            tail.insert(0, unit)
            total += cost
        # 退化保护：如果整个切片都能塞进 overlap，就把第一个 unit 丢掉，
        # 否则下一个切片会和上一个完全相同（无限重复）。
        if len(tail) == len(self._units) and len(tail) > 1:
            tail = tail[1:]
            total -= self.counter(tail[0].text) if tail else 0
        return tail, total

    def flush(self, reason: str, *, carry_overlap: bool) -> None:
        if self._units:
            self.planned.append(_Planned(units=tuple(self._units), reason=reason))
        if carry_overlap:
            tail, total = self._tail_within_overlap()
            self._units = list(tail)
            self._tokens = total
        else:
            self._units = []
            self._tokens = 0

    def emit_single(self, unit: _Unit, reason: str) -> None:
        """整块独立成切片（表格 / 备注 / 硬切后的片段）。"""
        self.planned.append(_Planned(units=(unit,), reason=reason))

    # -- 主流程 -----------------------------------------------------------
    def feed(self, unit: _Unit) -> None:
        cost = self.counter(unit.text)

        # 1) 标题：无条件开新切片，且不携带上一节的尾巴。
        if unit.is_heading:
            self.flush(REASON_HEADING, carry_overlap=False)
            self._units = [unit]
            self._tokens = cost
            return

        # 2) 表格 / 备注：整块独立，前后正文都被它截断。
        if unit.kind != "text":
            self.flush(unit.kind, carry_overlap=False)
            self.emit_single(unit, unit.kind)
            return

        # 3) 单句就超过预算：硬切，切出来的片段各自独立成切片。
        if cost > self.chunk_size:
            self.flush(REASON_SIZE, carry_overlap=False)
            for piece in hard_split(unit.text, limit=self.chunk_size, counter=self.counter):
                self.emit_single(
                    _Unit(
                        text=piece,
                        page=unit.page,
                        kind=unit.kind,
                        block_number=unit.block_number,
                        heading_path=unit.heading_path,
                    ),
                    REASON_HARD_SPLIT,
                )
            return

        # 4) 常规：装不下就按 size 切，并把尾部 overlap 带到下一个切片。
        if self._units and self._tokens + cost > self.chunk_size:
            self.flush(REASON_SIZE, carry_overlap=True)
        self._units.append(unit)
        self._tokens += cost

    def close(self) -> list[_Planned]:
        self.flush(REASON_END, carry_overlap=False)
        return self.planned


def _to_draft(index: int, planned: _Planned, counter: TokenCounter, chunk_size: int) -> ChunkDraft:
    units = planned.units
    content = "\n".join(unit.text for unit in units)
    kinds = {unit.kind for unit in units}
    kind: BlockKind = kinds.pop() if len(kinds) == 1 else "text"
    token_count = counter(content)
    return ChunkDraft(
        chunk_index=index,
        page=min(unit.page for unit in units),
        page_end=max(unit.page for unit in units),
        kind=kind,
        section=" > ".join(units[0].heading_path) or None,
        content=content,
        token_count=token_count,
        content_hash=content_hash(content),
        heading_path=units[0].heading_path,
        block_numbers=tuple(sorted({unit.block_number for unit in units})),
        # 表格/备注超过预算时选择"不切"，但必须留下 oversized 标记。
        oversized=kind != "text" and token_count > chunk_size,
        reasons=(planned.reason,),
    )


def chunk_document(
    document: ParsedDocument,
    *,
    chunk_size: int | None = None,
    overlap: int | None = None,
    counter: TokenCounter | None = None,
) -> list[ChunkDraft]:
    """把清洗后的文档切成入库用的 `ChunkDraft` 列表。

    缺省取 `Settings`（`CHUNK_SIZE=400` / `CHUNK_OVERLAP=60`），显式传参覆盖。
    """
    settings = get_settings()
    size = settings.chunk_size if chunk_size is None else chunk_size
    gap = settings.chunk_overlap if overlap is None else overlap
    token_counter: TokenCounter = heuristic_counter if counter is None else counter

    if size <= 0:
        raise ValueError(f"chunk_size 必须为正数，收到 {size}")
    if gap < 0:
        raise ValueError(f"chunk_overlap 不能为负数，收到 {gap}")
    if gap >= size:
        raise ValueError(f"chunk_overlap({gap}) 必须小于 chunk_size({size})，否则切片不会前进")

    units = _build_units(document)
    if not units:
        raise EmptyTextLayerError(
            "没有可切片的正文",
            detail=f"文档 {document.source_name} 清洗后没有任何非空块",
        )

    packer = _Packer(chunk_size=size, overlap=gap, counter=token_counter)
    for unit in units:
        packer.feed(unit)

    drafts = [
        _to_draft(index, planned, token_counter, size)
        for index, planned in enumerate(packer.close())
    ]
    return [draft for draft in drafts if draft.content.strip()]
