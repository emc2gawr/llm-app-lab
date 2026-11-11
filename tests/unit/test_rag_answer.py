"""W5-D4：生成答案与引用解析（纯函数 + 假客户端，不联网）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.providers.base import LLMResponse
from lab.rag.answer import (
    ABSTAIN_ANSWER,
    QUOTE_MAX_CHARS,
    abstain_reason,
    answer_from_hits,
    build_messages,
    format_context,
    looks_abstained,
    parse_citations,
)

_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


@dataclass(frozen=True)
class _Hit:
    """满足 `AnswerHit` 协议的最小命中（运行时只按属性取值）。"""

    chunk_id: int
    page: int
    content: str
    filename: str = "report.pdf"
    doc_type: str = "pdf"
    section: str | None = None
    distance: float | None = 0.3
    document_id: uuid.UUID = _DOC


class _FakeClient:
    """记录调用参数的假客户端：回答内容由构造时给定。"""

    def __init__(
        self, content: str, *, prompt_tokens: int = 100, completion_tokens: int = 20
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._content = content
        self._prompt_tokens = prompt_tokens
        self._completion_tokens = completion_tokens

    def complete(
        self,
        messages: Any,
        *,
        temperature: float,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "model": model,
            }
        )
        return LLMResponse(
            content=self._content,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(
                prompt_tokens=self._prompt_tokens, completion_tokens=self._completion_tokens
            ),
            cost_usd=0.000125,
            latency_ms=420,
        )


def _settings(**overrides: Any) -> Settings:
    """显式构造，不读 `.env`（否则开发机与 CI 结果不同）。"""
    base: dict[str, Any] = {
        "LLM_API_KEY": "sk-test-hermetic",
        "EMBEDDING_API_KEY": None,
        "OCR_API_KEY": None,
        "RERANK_API_KEY": None,
    }
    base.update(overrides)
    return Settings.model_validate(base)


def test_format_context_numbers_hits_from_one() -> None:
    hits = [
        _Hit(chunk_id=7, page=3, content="  第一段正文  "),
        _Hit(chunk_id=8, page=4, content="第二段"),
    ]

    text = format_context(hits)

    assert text.startswith("[1] report.pdf · 第 3 页\n第一段正文")
    assert "[2] report.pdf · 第 4 页\n第二段" in text


def test_format_context_includes_section_when_present() -> None:
    hit = _Hit(chunk_id=1, page=9, content="正文", section="3 结论 > 3.2 展望")

    assert "report.pdf · 第 9 页 · 3 结论 > 3.2 展望" in format_context([hit])


def test_build_messages_puts_rules_in_system_and_material_in_user() -> None:
    messages = build_messages(
        "为什么做数据要素市场化", [_Hit(chunk_id=1, page=2, content="资料正文")]
    )

    assert [message["role"] for message in messages] == ["system", "user"]
    assert "只用" in messages[0]["content"] or "只能使用" in messages[0]["content"]
    assert "【资料】" in messages[1]["content"]
    assert "【问题】" in messages[1]["content"]
    assert "为什么做数据要素市场化" in messages[1]["content"]


def test_abstain_reason_rejects_empty_hits() -> None:
    assert abstain_reason([], 0.55) == "检索没有命中任何片段"


def test_abstain_reason_does_not_abstain_when_no_distance_available() -> None:
    hits = [_Hit(chunk_id=1, page=1, content="正文", distance=None)]

    assert abstain_reason(hits, 0.55) is None


def test_abstain_reason_uses_best_distance() -> None:
    hits = [
        _Hit(chunk_id=1, page=1, content="远", distance=0.81),
        _Hit(chunk_id=2, page=2, content="近", distance=0.42),
    ]

    assert abstain_reason(hits, 0.55) is None


def test_abstain_reason_reports_when_best_distance_exceeds_threshold() -> None:
    hits = [_Hit(chunk_id=1, page=1, content="远", distance=0.902)]

    reason = abstain_reason(hits, 0.55)

    assert reason is not None
    assert "0.902" in reason
    assert "0.55" in reason


def test_parse_citations_keeps_first_appearance_order_and_dedupes() -> None:
    hits = [_Hit(chunk_id=1, page=1, content="A"), _Hit(chunk_id=2, page=2, content="B")]

    citations, invalid = parse_citations("结论一[2]，结论二[1][2]。", hits)

    assert [item.index for item in citations] == [2, 1]
    assert [item.chunk_id for item in citations] == [2, 1]
    assert invalid == []


def test_parse_citations_collects_out_of_range_numbers() -> None:
    hits = [_Hit(chunk_id=1, page=1, content="A")]

    citations, invalid = parse_citations("有依据[1]，也有乱指[99][0][99]。", hits)

    assert [item.index for item in citations] == [1]
    assert invalid == [99, 0]


def test_parse_citations_returns_empty_when_model_never_cites() -> None:
    citations, invalid = parse_citations(
        "这是一段没有引用的回答。", [_Hit(chunk_id=1, page=1, content="A")]
    )

    assert citations == []
    assert invalid == []


def test_quote_is_compacted_and_truncated() -> None:
    long_content = "  第一句  有\n换行  " + "填充" * QUOTE_MAX_CHARS

    citations, _ = parse_citations("[1]", [_Hit(chunk_id=1, page=1, content=long_content)])

    quote = citations[0].quote
    assert "\n" not in quote
    assert len(quote) <= QUOTE_MAX_CHARS
    assert quote.endswith("…")


def test_answer_from_hits_uses_temperature_zero_and_parses_citations() -> None:
    client = _FakeClient("流动性投放要看 MLF 与逆回购[1]。")
    hits = [_Hit(chunk_id=5, page=7, content="央行通过 MLF 投放流动性。", distance=0.31)]

    result = answer_from_hits("央行怎么看待流动性投放", hits, client=client, settings=_settings())

    assert result.answer == "流动性投放要看 MLF 与逆回购[1]。"
    assert [item.index for item in result.citations] == [1]
    assert result.citations[0].page == 7
    assert result.invalid_citations == []
    assert result.uncited is False
    assert (result.prompt_tokens, result.completion_tokens, result.total_tokens) == (100, 20, 120)
    assert result.cost_usd == pytest.approx(0.000125)
    assert client.calls[0]["temperature"] == 0.0
    assert client.calls[0]["max_tokens"] == _settings().answer_max_tokens


def test_answer_from_hits_marks_uncited_when_model_ignores_material() -> None:
    client = _FakeClient("这是一段完全没有标注来源的回答。")

    result = answer_from_hits(
        "问", [_Hit(chunk_id=1, page=1, content="资料")], client=client, settings=_settings()
    )

    assert result.citations == []
    assert result.uncited is True


def test_answer_from_hits_strips_whitespace() -> None:
    client = _FakeClient("  答案正文[1]  \n")

    result = answer_from_hits(
        "问", [_Hit(chunk_id=1, page=1, content="资料")], client=client, settings=_settings()
    )

    assert result.answer == "答案正文[1]"


def test_abstain_answer_text_is_stable() -> None:
    assert ABSTAIN_ANSWER.endswith("这个问题。")


def test_looks_abstained_recognises_the_fixed_phrase() -> None:
    """只认提示词里规定的固定话术 —— 这是它能当信号的前提。"""
    assert looks_abstained(ABSTAIN_ANSWER)
    assert looks_abstained("知识库里没有找到足够依据。资料仅显示美联储维持利率不变 [4]。")


def test_looks_abstained_ignores_normal_answers() -> None:
    assert not looks_abstained("2024年上半年GDP同比增长5.0% [1]。")
    assert not looks_abstained("")


def test_looks_abstained_is_not_fuzzy_matching() -> None:
    """宽松匹配会把正常作答误判成拒答 —— 这条就是防止有人把它改宽。"""
    assert not looks_abstained("资料未提及下一季度数据，但上半年同比增长 5.0% [1]。")
    assert not looks_abstained("无法确定具体日期，仅能给出区间 [2]。")
