"""W5-D1：query 理解 —— 意图分流 + 多轮指代改写。

两件事，成本刻意不同：

- **意图分流是规则**：打招呼、道谢这类输入直接短回，不进检索、不调模型。
  用规则是因为它便宜、可测、可解释；用 LLM 判意图要么多一次调用，要么引入不确定性。
  （工具意图留 W7，那时才有工具可分流。）
- **指代改写调一次小模型**：多轮里「那第二点呢」「它怎么配置」这种问题，
  原样送进检索一定召回错的片段。改写就是在检索前把问题补全成独立句。

改写只在**真有历史 + 真像指代**时才发生（`needs_rewrite()`），
其余情况直接返回原问题 —— 一次问答的延迟预算本来就紧（实测端到端 2.2s）。
改写失败（模型报错 / 输出为空 / 输出离谱）一律降级成原问题，绝不因此让问答失败。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

from lab.core.config import Settings, get_settings
from lab.core.cost import Usage
from lab.rag.conversation import (
    INTENT_CHAT,
    INTENT_KNOWLEDGE,
    DialogueTurn,
    format_history,
)

#: 出现这些词，八成在指代上文。
REFERENTIAL_WORDS = (
    "它",
    "他",
    "她",
    "这个",
    "那个",
    "这位",
    "该",
    "上述",
    "前者",
    "后者",
    "这些",
    "那些",
    "上面",
    "刚才",
    "第二点",
    "第一点",
    "第三点",
    "第2点",
    "还有呢",
    "继续",
)

#: 短到没有独立信息量的追问也算需要改写（「为什么」「怎么做」）。
SHORT_QUESTION_CHARS = 8

#: 纯寒暄 / 道谢：直接短回，不进检索。
CHITCHAT_PATTERNS = re.compile(
    r"^(你好|您好|嗨|哈喽|hi|hello|在吗|在不在|谢谢|多谢|感谢|再见|拜拜|早上好|下午好|晚上好|早)[!！?？。~\s]*$",
    re.IGNORECASE,
)

#: 改写结果超过这个长度就认为模型在"解释"而不是"改写"，直接降级。
MAX_REWRITTEN_CHARS = 200

REWRITE_SYSTEM_PROMPT = (
    "你在做检索前的查询改写。给你一段对话历史和用户的新问题，"
    "把新问题改写成一句**可以独立检索**的完整问题：补全代词指代（它/这个/那第二点），"
    "保留原问题里的专有名词与限定条件，不要回答问题、不要解释、不要加引号。"
    "只输出改写后的那一句话。"
)


class CompletionClient(Protocol):
    """改写只需要 `complete`，与 `LLMClient` 结构兼容（单测塞假客户端即可）。"""

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int | None = None,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class RewriteOutcome:
    """一次改写的结果；`applied=False` 时 `rewritten` 恒等于原问题。"""

    question: str
    rewritten: str
    applied: bool
    reason: str | None
    took_ms: float
    tokens: int = 0

    @property
    def changed(self) -> bool:
        return self.rewritten.strip() != self.question.strip()


def classify_intent(question: str) -> str:
    """规则意图分流：只有寒暄/道谢走 chat，其余都按知识库问题处理。"""
    return INTENT_CHAT if CHITCHAT_PATTERNS.match(question.strip()) else INTENT_KNOWLEDGE


def needs_rewrite(question: str, turns: list[DialogueTurn]) -> bool:
    """有历史 + (含指代词 或 短到没信息量) 才值得花一次模型调用。"""
    if not turns:
        return False
    stripped = question.strip()
    if len(stripped) <= SHORT_QUESTION_CHARS:
        return True
    return any(word in stripped for word in REFERENTIAL_WORDS)


def build_rewrite_messages(question: str, turns: list[DialogueTurn]) -> list[dict[str, str]]:
    """系统规则 + 「历史 + 新问题」的用户消息。"""
    history = format_history(turns) or "（无）"
    user = f"【对话历史】\n{history}\n\n【新问题】\n{question}\n\n只输出改写后的那一句话。"
    return [
        {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _clean(text: str) -> str:
    """去掉引号/「改写：」前缀，只留第一行。"""
    first_line = text.strip().splitlines()[0].strip() if text.strip() else ""
    for prefix in ("改写后：", "改写：", "问题：", "答："):
        if first_line.startswith(prefix):
            first_line = first_line[len(prefix) :].strip()
    return first_line.strip().strip("「」\"'“”")


def _skip(question: str, reason: str) -> RewriteOutcome:
    return RewriteOutcome(
        question=question, rewritten=question, applied=False, reason=reason, took_ms=0.0
    )


async def rewrite_question(
    question: str,
    turns: list[DialogueTurn],
    *,
    client: CompletionClient,
    settings: Settings | None = None,
) -> RewriteOutcome:
    """把指代型追问改写成独立问题；任何异常都降级成原问题。"""
    resolved = settings or get_settings()
    if not resolved.rewrite_enabled:
        return _skip(question, "改写被配置关闭（REWRITE_ENABLED=false）")
    if not turns:
        return _skip(question, "没有历史轮次，不需要改写")
    if not needs_rewrite(question, turns):
        return _skip(question, "问题自带足够信息，不需要改写")

    started = time.perf_counter()
    try:
        result = client.complete(
            build_rewrite_messages(question, turns),
            temperature=0.0,
            max_tokens=resolved.rewrite_max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 - 改写是增强项，任何失败都降级
        return _skip(question, f"改写失败，改用原问题：{type(exc).__name__}")

    took_ms = round((time.perf_counter() - started) * 1000, 1)
    usage: Usage | None = getattr(result, "usage", None)
    tokens = 0
    if usage is not None:
        tokens = int(getattr(usage, "total_tokens", 0) or 0)

    cleaned = _clean(getattr(result, "content", "") or "")
    if not cleaned:
        return RewriteOutcome(
            question=question,
            rewritten=question,
            applied=False,
            reason="改写结果为空，改用原问题",
            took_ms=took_ms,
            tokens=tokens,
        )
    if len(cleaned) > MAX_REWRITTEN_CHARS:
        return RewriteOutcome(
            question=question,
            rewritten=question,
            applied=False,
            reason=f"改写结果过长（{len(cleaned)} 字），改用原问题",
            took_ms=took_ms,
            tokens=tokens,
        )
    return RewriteOutcome(
        question=question,
        rewritten=cleaned,
        applied=cleaned.strip() != question.strip(),
        reason=None if cleaned.strip() != question.strip() else "改写结果与原问题相同",
        took_ms=took_ms,
        tokens=tokens,
    )
