"""生成答案、强制引用、低置信拒答：只做「命中 → 答案」，不碰 HTTP 与数据库。

模型只在句尾标 `[n]`，`[n]` → 引用元数据由 `parse_citations()` 解析；拒答用距离阈值
这个绝对量尺，不依赖模型自述。
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lab.core.config import Settings, get_settings
from lab.rag.errors import EmptyAnswerError

#: 系统提示词：强制引用，资料不足要说不知道。
ANSWER_SYSTEM_PROMPT = (
    "你是一个只依据给定资料回答问题的助手，必须遵守以下规则：\n"
    "1. 只能使用【资料】里的内容回答，不得引入资料以外的知识，不得推测。\n"
    "2. 每句结论后面必须用 [n] 标注来源，n 是资料前的编号；一句可标多个，例如 [1][3]。\n"
    "3. 只有【资料】确实缺少回答所需的关键信息时，才回答“知识库里没有找到足够依据”并说明缺什么；\n"
    "   资料里有一部分依据时，先用资料作答，不要因为信息不全就拒答。\n"
    "4. 用中文简洁作答（不超过 300 字），不要整段复制资料原文。"
)

#: 拒答文案（不调用模型）。
ABSTAIN_ANSWER = "知识库里没有找到足够依据来回答这个问题。"

#: 模型自陈「没有依据」的固定话术，第二拒答信号（`uncited=False` 时也能识别）。
#: W6 实测（120 条）：只看距离阈值准确率 0.8250（漏拒 21 条），加上它 0.9583（漏拒 1 条）。
ABSTAIN_MARKER = "没有找到足够依据"


def looks_abstained(answer: str) -> bool:
    """答案正文里有没有自陈「找不到依据」。

    宁可漏判不可误判：只认规则 3 要求的固定话术，不做宽松匹配（否则「资料未提及 X，但
    Y 是 5%」这类正常作答会被误判）。返回 True 时保留答案与引用，但这一轮记为拒答。
    """
    return ABSTAIN_MARKER in answer


#: 引用片段最大长度：太长撑大响应，太短定位不到原文。
QUOTE_MAX_CHARS = 240

#: 重试时的生成额度上限：推理模型会把 token 全花在思考上，翻倍一次通常够写正文。
_MAX_ANSWER_TOKENS = 4096

#: 空答案重试时补的要求：明确要正文，不要只输出思考过程。
_EMPTY_ANSWER_NUDGE = (
    "上一次没有返回任何正文（可能把额度用在了思考上）。请直接输出答案正文，不要输出思考过程。"
)

#: 有命中却没有 `[n]` 时重试的要求：引用是硬约束，缺引用等于幻觉高危。
_CITATION_NUDGE = "上一次答案没有按要求标注引用。请重写答案，每句结论后都要用 [n] 标注来源。"

_CITATION_RE = re.compile(r"\[(\d{1,3})\]")


class AnswerHit(Protocol):
    """生成阶段需要的命中外形（`SearchHit` / `HybridHit` 都满足）。"""

    @property
    def chunk_id(self) -> int: ...

    @property
    def document_id(self) -> uuid.UUID: ...

    @property
    def filename(self) -> str: ...

    @property
    def doc_type(self) -> str: ...

    @property
    def page(self) -> int: ...

    @property
    def section(self) -> str | None: ...

    @property
    def content(self) -> str: ...

    @property
    def distance(self) -> float | None: ...


@dataclass(frozen=True, slots=True)
class Citation:
    """答案里 `[n]` 对应的可点开定位的引用。"""

    index: int
    chunk_id: int
    document_id: uuid.UUID
    filename: str
    doc_type: str
    page: int
    section: str | None
    quote: str
    distance: float | None


@dataclass(frozen=True, slots=True)
class GeneratedAnswer:
    """一次生成的结果（不含检索部分）。"""

    answer: str
    citations: list[Citation]
    invalid_citations: list[int]
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    took_ms: float

    @property
    def uncited(self) -> bool:
        """有答案却没有任何有效引用 —— 幻觉高危信号。"""
        return not self.citations


def _where(hit: AnswerHit) -> str:
    """`文件名 · 第 N 页 · 章节`，章节可能为空。"""
    parts = [hit.filename, f"第 {hit.page} 页"]
    if hit.section:
        parts.append(hit.section)
    return " · ".join(parts)


def format_context(hits: Sequence[AnswerHit]) -> str:
    """把命中排成带编号的资料块（编号从 1 开始，与 `[n]` 对应）。"""
    blocks = [
        f"[{index}] {_where(hit)}\n{hit.content.strip()}" for index, hit in enumerate(hits, 1)
    ]
    return "\n\n".join(blocks)


def build_messages(
    question: str,
    hits: Sequence[AnswerHit],
    *,
    history: str = "",
) -> list[dict[str, str]]:
    """拼成 LLMClient 的消息：system 放规则，user 放历史 + 资料 + 问题。"""
    parts = [f"【资料】\n{format_context(hits)}"]
    if history:
        parts.insert(0, f"【对话历史】\n{history}")
    user = "\n\n".join(parts) + f"\n\n【问题】\n{question}\n\n请按规则作答。"
    return [
        {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def abstain_reason(hits: Sequence[AnswerHit], threshold: float) -> str | None:
    """低置信拒答：最相关片段的余弦距离超过阈值即拒答，返回原因或 None。

    BM25 模式没有距离时一律不拒答（缺量尺时宁可答，允许引用为空告警）。
    """
    if not hits:
        return "检索没有命中任何片段"
    available: list[float] = []
    for hit in hits:
        distance = getattr(hit, "distance", None)
        if distance is not None:
            available.append(float(distance))
    if not available:
        return None
    best = min(available)
    if best > threshold:
        return f"最相关片段距离 {best:.3f} 超过阈值 {threshold:.2f}"
    return None


def _quote(hit: AnswerHit) -> str:
    text = " ".join(hit.content.split())
    if len(text) <= QUOTE_MAX_CHARS:
        return text
    return text[: QUOTE_MAX_CHARS - 1] + "…"


def _to_citation(hit: AnswerHit, index: int) -> Citation:
    return Citation(
        index=index,
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        filename=hit.filename,
        doc_type=hit.doc_type,
        page=hit.page,
        section=hit.section,
        quote=_quote(hit),
        distance=hit.distance,
    )


def parse_citations(answer: str, hits: Sequence[AnswerHit]) -> tuple[list[Citation], list[int]]:
    """把答案里的 `[n]` 解析成引用，返回 (有效引用, 越界编号)；同编号只算一次。"""
    seen: list[int] = []
    invalid: list[int] = []
    for match in _CITATION_RE.finditer(answer):
        index = int(match.group(1))
        if 1 <= index <= len(hits):
            if index not in seen:
                seen.append(index)
        elif index not in invalid:
            invalid.append(index)
    return [_to_citation(hits[index - 1], index) for index in seen], invalid


def _complete(
    client: Any,
    messages: list[dict[str, str]],
    *,
    settings: Settings,
    max_tokens: int,
    model: str | None,
) -> Any:
    """按答案生成的固定参数调一次模型。"""
    return client.complete(
        messages,
        temperature=settings.answer_temperature,
        max_tokens=max_tokens,
        model=model,
    )


def answer_from_hits(
    question: str,
    hits: Sequence[AnswerHit],
    *,
    client: Any,
    settings: Settings | None = None,
    history: str = "",
    model: str | None = None,
) -> GeneratedAnswer:
    """调模型生成答案并解析引用。

    空正文（推理模型烧光额度）与「有命中却没有 `[n]`」各重试一次；重试后仍为空抛
    `EmptyAnswerError`，不把空答案当成功返回。`client` 只需
    `complete(messages, *, temperature, max_tokens, model) -> LLMResponse`。
    """
    resolved = settings or get_settings()
    started = time.perf_counter()
    messages = build_messages(question, hits, history=history)
    budget = min(max(resolved.answer_max_tokens, 1), _MAX_ANSWER_TOKENS)
    budgets = tuple(
        dict.fromkeys([budget, min(budget * 2, _MAX_ANSWER_TOKENS), _MAX_ANSWER_TOKENS])
    )
    result = _complete(client, messages, settings=resolved, max_tokens=budgets[0], model=model)
    answer = (result.content or "").strip()
    prompt_tokens = result.usage.prompt_tokens
    completion_tokens = result.usage.completion_tokens
    total_tokens = result.usage.total_tokens
    cost_usd = result.cost_usd

    # 推理模型把额度花在思考上时翻倍往往仍不够，直接给上限，少烧一次调用。
    retry_budgets = (_MAX_ANSWER_TOKENS,) if result.finish_reason == "length" else budgets[1:]
    attempts = 1 + len(retry_budgets)
    for retry_budget in retry_budgets:
        if answer:
            break
        retry_messages = [*messages, {"role": "user", "content": _EMPTY_ANSWER_NUDGE}]
        result = _complete(
            client, retry_messages, settings=resolved, max_tokens=retry_budget, model=model
        )
        answer = (result.content or "").strip()
        prompt_tokens += result.usage.prompt_tokens
        completion_tokens += result.usage.completion_tokens
        total_tokens += result.usage.total_tokens
        cost_usd += result.cost_usd

    citations, invalid = parse_citations(answer, hits)
    if answer and hits and not citations:
        retry_messages = [
            *messages,
            {"role": "assistant", "content": answer},
            {"role": "user", "content": _CITATION_NUDGE},
        ]
        second = _complete(
            client, retry_messages, settings=resolved, max_tokens=budget, model=model
        )
        prompt_tokens += second.usage.prompt_tokens
        completion_tokens += second.usage.completion_tokens
        total_tokens += second.usage.total_tokens
        cost_usd += second.cost_usd
        retry_answer = (second.content or "").strip()
        retry_citations, retry_invalid = parse_citations(retry_answer, hits)
        if retry_answer and retry_citations:
            result, answer, citations, invalid = (
                second,
                retry_answer,
                retry_citations,
                retry_invalid,
            )

    if not answer:
        raise EmptyAnswerError(
            "模型没有返回答案正文",
            detail=(
                f"模型 {result.model} 连续 {attempts} 次都没有返回正文"
                f"（最后一次 finish_reason={result.finish_reason}）；"
                "多半是把生成额度用在了思考上，请换非推理模型或调大 ANSWER_MAX_TOKENS。"
            ),
        )

    took_ms = (time.perf_counter() - started) * 1000
    return GeneratedAnswer(
        answer=answer,
        citations=citations,
        invalid_citations=invalid,
        model=result.model,
        provider=result.provider,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost_usd=cost_usd,
        took_ms=round(took_ms, 1),
    )
