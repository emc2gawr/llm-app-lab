"""W5-D5：多轮会话的读写（纯逻辑 + 假 session，不连库）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lab.db.models import Conversation
from lab.rag.conversation import (
    HISTORY_ANSWER_CHARS,
    DialogueTurn,
    citations_to_snapshot,
    format_history,
    load_recent,
    next_turn_index,
    save_turn,
    summarize_earlier,
    to_turn,
)

_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _turn(index: int, *, answer: str | None = None) -> DialogueTurn:
    return DialogueTurn(
        question=f"第 {index} 个问题",
        answer=f"第 {index} 个回答" if answer is None else answer,
        citations=[{"index": 1, "chunk_id": index, "page": index}],
        turn_index=index,
    )


class _Result:
    def __init__(self, rows: Sequence[Any]) -> None:
        self._rows = list(rows)

    def scalars(self) -> Sequence[Any]:
        return list(self._rows)

    def scalar_one(self) -> Any:
        return self._rows[0]


class _Session:
    """只实现被测代码用到的那几个方法。"""

    def __init__(self, *, rows: Sequence[Any] = (), scalar: Any = 0) -> None:
        self._rows = list(rows)
        self._scalar = scalar
        self.statements: list[Any] = []
        self.added: list[Any] = []
        self.flushed = 0

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        if self._rows:
            return _Result(self._rows)
        return _Result([self._scalar])

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        self.flushed += 1


def _session(*, rows: Sequence[Any] = (), scalar: Any = 0) -> AsyncSession:
    return cast("AsyncSession", _Session(rows=rows, scalar=scalar))


def test_to_turn_copies_orm_fields() -> None:
    row = Conversation(
        session_id="s1",
        turn_index=2,
        question="问",
        answer="答",
        citations=[{"index": 1}],
        rewritten_question="改写问",
        abstained=False,
        intent="knowledge",
    )

    turn = to_turn(row)

    assert turn.question == "问"
    assert turn.answer == "答"
    assert turn.citations == [{"index": 1}]
    assert turn.rewritten_question == "改写问"
    assert turn.turn_index == 2


def test_format_history_uses_readable_roles_and_clips() -> None:
    long_answer = "答" * (HISTORY_ANSWER_CHARS + 50)

    text = format_history([_turn(1, answer=long_answer), _turn(2)])

    assert "用户：第 1 个问题" in text
    assert "助手：" in text
    # 长答案被截断并加省略号
    assert "…" in text
    assert len(text.splitlines()[1]) <= HISTORY_ANSWER_CHARS + len("助手：") + 1


def test_format_history_is_empty_without_turns() -> None:
    assert format_history([]) == ""


def test_format_history_marks_abstained_turns() -> None:
    turn = DialogueTurn(question="问", answer="", citations=[], abstained=True)

    assert "（已拒答，没有作答）" in format_history([turn])


def test_summarize_earlier_keeps_recent_out() -> None:
    turns = [_turn(0), _turn(1), _turn(2)]

    text = summarize_earlier(turns, keep_last=1)

    assert text.startswith("更早的提问（共 2 轮）：")
    assert "第 0 个问题" in text
    assert "第 2 个问题" not in text


def test_summarize_earlier_zero_keeps_none() -> None:
    text = summarize_earlier([_turn(0), _turn(1)], keep_last=0)

    assert "共 2 轮" in text


def test_summarize_earlier_rejects_negative_keep_last() -> None:
    with pytest.raises(ValueError, match="keep_last"):
        summarize_earlier([_turn(0)], keep_last=-1)


async def test_load_recent_returns_ascending_order() -> None:
    # 数据库按 turn_index DESC 给回来的行
    rows = [
        Conversation(session_id="s1", turn_index=2, question="q2", answer="a2", citations=[]),
        Conversation(session_id="s1", turn_index=1, question="q1", answer="a1", citations=[]),
    ]
    session = _session(rows=rows)

    turns = await load_recent(session, "s1", limit=2)

    assert [turn.turn_index for turn in turns] == [1, 2]


async def test_load_recent_skips_query_when_unused() -> None:
    raw = _Session()
    session = cast("AsyncSession", raw)

    assert await load_recent(session, "", limit=3) == []
    assert await load_recent(session, "s1", limit=0) == []
    assert raw.statements == []


async def test_next_turn_index_returns_int() -> None:
    session = _session(scalar=7)

    assert await next_turn_index(session, "s1") == 7


async def test_save_turn_assigns_fields_and_flushes() -> None:
    raw = _Session(scalar=4)
    session = cast("AsyncSession", raw)

    row = await save_turn(
        session,
        session_id="s1",
        question="问",
        answer="答",
        citations=[{"index": 1}],
        rewritten_question="改写后",
        abstained=False,
        intent="knowledge",
    )

    assert row.session_id == "s1"
    assert row.turn_index == 4
    assert row.question == "问"
    assert row.rewritten_question == "改写后"
    assert raw.added == [row]
    assert raw.flushed == 1


def test_citations_to_snapshot_is_json_friendly() -> None:
    class _Citation:
        index = 1
        chunk_id = 42
        document_id = _DOC
        filename = "a.pdf"
        page = 7
        section = "1 引言"
        distance = 0.31

    snapshot = citations_to_snapshot([_Citation()])

    assert snapshot == [
        {
            "index": 1,
            "chunk_id": 42,
            "document_id": str(_DOC),
            "filename": "a.pdf",
            "page": 7,
            "section": "1 引言",
            "distance": 0.31,
        }
    ]
