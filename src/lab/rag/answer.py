"""W5-D4：生成答案、强制引用、低置信拒答。

这一层只做"命中 → 答案"的翻译，不碰 HTTP、不碰数据库（检索结果由调用方传进来），
所以可以用一个假 LLM 客户端把三种情形全测到：正常引用、越界引用、拒答。

三条设计：

1. **引用由后端生成，不让模型自由发挥**。模型只负责在句尾标 `[n]`，`n` 是资料编号；
   `[n]` → `{filename, page, section, quote, chunk_id}` 的映射在 `parse_citations()` 里做。
   越界编号（`[99]`）不静默丢弃，单独放进 `invalid_citations`，让调用方知道模型在乱指。
2. **拒答用绝对量尺，不用模型自述**。`distance > ANSWER_DISTANCE_THRESHOLD` 就不调模型、
   直接回"知识库里没有找到足够依据"——省一次生成费用，也让拒答可量化、可回归。
   BM25 模式没有向量距离，此时不拒答（硬判会误杀），`abstain_reason()` 返回 None。
3. **温度 0**。这不是写作任务，是要"照着资料复述+标注来源"，任何采样创意都是幻觉来源。
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lab.core.config import Settings, get_settings

#: 系统提示词：四条规则对应课程里的"强制引用 + 不确定要说不知道"。
ANSWER_SYSTEM_PROMPT = (
    "你是一个只依据给定资料回答问题的助手，必须遵守以下规则：\n"
    "1. 只能使用【资料】里的内容回答，不得引入资料以外的知识，不得推测。\n"
    "2. 每句结论后面必须用 [n] 标注来源，n 是资料前的编号；一句可标多个，例如 [1][3]。\n"
    "3. 如果【资料】不足以回答，直接回答“知识库里没有找到足够依据”，不要编造。\n"
    "4. 用中文简洁作答（不超过 200 字），不要整段复制资料原文。"
)

#: 拒答时返回的固定文案（不调用模型）。
ABSTAIN_ANSWER = "知识库里没有找到足够依据来回答这个问题。"

#: 模型自陈"没有依据"时用的固定话术，会出现在答案正文里。
#: 这是**第二拒答信号**：后端阈值拒答（`abstain_reason`）和"零引用"（`uncited`）
#: 都是结构化的，但模型经常一边说"资料未给出 X"一边把找到的那部分照常引用上 ——
#: 此时 `uncited=False`，只看前两个信号会把它算成"作答了"。
#:
#: W6 实测（120 条评测集）：只按距离阈值判拒答，准确率 0.8250（漏拒 21 条）；
#: 加上这个信号后 0.9583（漏拒 1 条）。漏掉的 21 条全是无答案题，
#: 答案正文都写着"知识库里没有找到足够依据"，只是距离没过 0.55。
ABSTAIN_MARKER = "没有找到足够依据"


def looks_abstained(answer: str) -> bool:
    """答案正文里有没有自陈"找不到依据"。

    宁可漏判不可误判：只认这一句固定话术（`ANSWER_SYSTEM_PROMPT` 规则 3 要求模型
    资料不足时直接这么说），不做"未提及/无法"之类的宽松匹配 ——
    宽松匹配会把"资料未提及 X，但 Y 是 5%"这种正常作答误判成拒答。

    调用方拿到 True 时应当：保留答案与引用（它们是真的），
    但把这一轮标记成"拒答"，而不是当成一次成功作答。
    """
    return ABSTAIN_MARKER in answer


#: 引用片段的最大长度：太长会把响应撑大，太短又定位不到原文。
QUOTE_MAX_CHARS = 240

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
        """模型说了话却一个有效引用都没给 —— 幻觉的高危信号，要暴露给调用方。"""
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
    """拼成 LLMClient 吃的消息列表：system 放规则，user 放历史 + 资料 + 问题。

    `history` 为空时与 D4 的消息完全一致 —— 多轮是增量，不改变单轮行为。
    """
    parts = [f"【资料】\n{format_context(hits)}"]
    if history:
        # 历史放在资料之前：模型先看"刚才聊到哪"，再看"这次给了什么依据"。
        parts.insert(0, f"【对话历史】\n{history}")
    user = "\n\n".join(parts) + f"\n\n【问题】\n{question}\n\n请按规则作答。"
    return [
        {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def abstain_reason(hits: Sequence[AnswerHit], threshold: float) -> str | None:
    """低置信拒答：最相关片段的余弦距离超过阈值就判定"知识库里没有"。

    返回 None 表示可以作答。BM25 模式没有距离（全为 None）时不拒答：
    缺量尺时宁可答（并允许引用为空告警），也不要凭一个不存在的阈值硬杀。
    """
    if not hits:
        return "检索没有命中任何片段"
    # 显式收窄成一个 `list[float]`：直接写列表推导的话 mypy 看不到过滤后的类型。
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
    """把答案里的 `[n]` 解析成引用，返回 (有效引用, 越界编号)。

    有效引用按"在答案里首次出现的顺序"排列；同一编号只算一次。
    """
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


def answer_from_hits(
    question: str,
    hits: Sequence[AnswerHit],
    *,
    client: Any,
    settings: Settings | None = None,
    history: str = "",
    model: str | None = None,
) -> GeneratedAnswer:
    """调一次模型生成答案并解析引用。

    `client` 只需有 `complete(messages, *, temperature, max_tokens, model) -> LLMResponse`，
    因此单测可以直接塞一个假客户端，不用碰网络。

    `model` 是可选的目标模型（`provider/name` 全名）。不传就用客户端的默认部署，
    与之前一字不差；传了就由 `LLMClient` 决定，未知的具名前缀在那里抛
    `UnknownModelError` → 422。**只影响生成段**：检索段的 embedding 模型不能
    按请求切换，理由见 `docs/progress.md` 的「W6.5 补 3」。
    """
    resolved = settings or get_settings()
    started = time.perf_counter()
    messages = build_messages(question, hits, history=history)
    result = client.complete(
        messages,
        temperature=resolved.answer_temperature,
        max_tokens=resolved.answer_max_tokens,
        model=model,
    )
    took_ms = (time.perf_counter() - started) * 1000
    answer = (result.content or "").strip()
    citations, invalid = parse_citations(answer, hits)
    return GeneratedAnswer(
        answer=answer,
        citations=citations,
        invalid_citations=invalid,
        model=result.model,
        provider=result.provider,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
        total_tokens=result.usage.total_tokens,
        cost_usd=result.cost_usd,
        took_ms=round(took_ms, 1),
    )
