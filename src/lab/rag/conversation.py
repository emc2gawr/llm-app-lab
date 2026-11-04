"""W5-D5：多轮会话的读写与历史压缩。

三条设计：

1. **只读最近 N 轮**。全历史塞 prompt 是 context rot 的头号来源（`02:311` 的常见坑），
   所以 `load_recent()` 用 `turn_index DESC LIMIT n`，再翻回正序。
2. **更早的轮次压成摘要**，但**不调 LLM 做摘要**：多一次模型调用就多一次钱和延迟，
   而"用户问过什么"只需要一句带过。`summarize_earlier()` 取每轮问题 + 答案开头，
   确定性、可测试、零成本。
3. **citations 存快照，不存外键**。回答当时的依据必须能原样复现，
   哪怕之后文档被重新切过（`models.py` 里 `Conversation.citations` 的注释同义）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lab.db.models import Conversation

#: 历史里每条答案保留多少字符：够让模型知道"上一轮说了什么"，又不至于挤掉资料。
HISTORY_ANSWER_CHARS = 160

#: 摘要里每轮问题保留多少字符。
SUMMARY_QUESTION_CHARS = 80

INTENT_KNOWLEDGE = "knowledge"
INTENT_CHAT = "chat"


@dataclass(frozen=True, slots=True)
class DialogueTurn:
    """一轮问答（历史上下文的最小单元）。"""

    question: str
    answer: str
    citations: list[dict[str, Any]]
    rewritten_question: str | None = None
    abstained: bool = False
    intent: str = INTENT_KNOWLEDGE
    turn_index: int = 0
    created_at: datetime | None = None


def _clip(text: str, limit: int) -> str:
    """压空白 + 截断；空的答案用占位符，别让历史里出现空行让人误解。"""
    compact = " ".join((text or "").split())
    if not compact:
        return "（已拒答，没有作答）"
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def to_turn(row: Conversation) -> DialogueTurn:
    """把 ORM 行转成不可变的历史单元。"""
    return DialogueTurn(
        question=row.question,
        answer=row.answer or "",
        citations=list(row.citations or []),
        rewritten_question=row.rewritten_question,
        abstained=row.abstained,
        intent=row.intent,
        turn_index=row.turn_index,
        created_at=row.created_at,
    )


def format_history(turns: list[DialogueTurn]) -> str:
    """把最近几轮拼成给模型看的对话历史。"""
    if not turns:
        return ""
    lines: list[str] = []
    for turn in turns:
        lines.append(f"用户：{turn.question}")
        lines.append(f"助手：{_clip(turn.answer, HISTORY_ANSWER_CHARS)}")
    return "\n".join(lines)


def summarize_earlier(turns: list[DialogueTurn], *, keep_last: int) -> str:
    """把 `turns[-keep_last:]` 之前的轮次压成一行摘要。"""
    if keep_last < 0:
        raise ValueError(f"keep_last 不能为负，收到 {keep_last}")
    earlier = turns[:-keep_last] if keep_last else list(turns)
    if not earlier:
        return ""
    questions = " → ".join(_clip(turn.question, SUMMARY_QUESTION_CHARS) for turn in earlier)
    return f"更早的提问（共 {len(earlier)} 轮）：{questions}"


async def load_recent(session: AsyncSession, session_id: str, *, limit: int) -> list[DialogueTurn]:
    """取某个会话最近 `limit` 轮，按时间正序返回。"""
    if limit <= 0 or not session_id:
        return []
    result = await session.execute(
        select(Conversation)
        .where(Conversation.session_id == session_id)
        .order_by(Conversation.turn_index.desc(), Conversation.created_at.desc())
        .limit(limit)
    )
    rows = list(result.scalars())
    rows.reverse()
    return [to_turn(row) for row in rows]


async def next_turn_index(session: AsyncSession, session_id: str) -> int:
    """这个会话的下一轮序号（从 0 开始）。"""
    result = await session.execute(
        select(func.coalesce(func.max(Conversation.turn_index) + 1, 0)).where(
            Conversation.session_id == session_id
        )
    )
    value = result.scalar_one()
    return int(value or 0)


async def save_turn(
    session: AsyncSession,
    *,
    session_id: str,
    question: str,
    answer: str,
    citations: list[dict[str, Any]],
    rewritten_question: str | None = None,
    abstained: bool = False,
    intent: str = INTENT_KNOWLEDGE,
) -> Conversation:
    """写一轮问答（只 flush，不 commit —— 事务边界留给调用方）。"""
    turn = Conversation(
        session_id=session_id,
        turn_index=await next_turn_index(session, session_id),
        question=question,
        answer=answer,
        citations=citations,
        rewritten_question=rewritten_question,
        abstained=abstained,
        intent=intent,
    )
    session.add(turn)
    await session.flush()
    return turn


def citations_to_snapshot(citations: list[Any]) -> list[dict[str, Any]]:
    """把 `Citation` 列表转成可 JSON 化的快照（存进 `conversations.citations`）。"""
    return [
        {
            "index": item.index,
            "chunk_id": item.chunk_id,
            "document_id": str(item.document_id),
            "filename": item.filename,
            "page": item.page,
            "section": item.section,
            "distance": item.distance,
        }
        for item in citations
    ]
