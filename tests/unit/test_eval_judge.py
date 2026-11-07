"""`lab.eval.judge` 的单测：判官解析、双评合并、位置随机化。

这些测试全部用假客户端，不碰网络 —— 判官本身是"最不可靠"的部件，
所以它的每一层退化（返回垃圾、抛异常、两次不一致）都要有确定的预期行为。
"""

from __future__ import annotations

from typing import Any

import pytest

from lab.eval.judge import (
    CONFLICT,
    FAIL,
    PASS,
    UNKNOWN,
    DualVerdict,
    Verdict,
    _format_chunks,
    build_faithfulness_messages,
    build_relevance_messages,
    judge_twice,
    merge_labels,
)


class FakeJudge:
    """按顺序吐出预设内容；也支持抛异常。"""

    def __init__(self, contents: list[str]) -> None:
        self._contents = contents
        self.calls: list[list[dict[str, str]]] = []

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> Any:
        assert isinstance(prompt, list)
        self.calls.append(prompt)
        content = self._contents.pop(0)
        return type("R", (), {"content": content})()


class BoomJudge:
    def complete(self, prompt: object, **kwargs: object) -> Any:
        raise RuntimeError("网络断了")


def test_extract_json_plain() -> None:
    """标准 JSON 直接解析。"""
    judge = FakeJudge(['{"label": "pass", "reason": "有依据"}'] * 2)
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == PASS
    assert verdict.first.reason == "有依据"


def test_extract_json_strips_code_fence() -> None:
    """模型爱包 ```json，要能剥掉。"""
    judge = FakeJudge(['```json\n{"label": "fail", "reason": "编造"}\n```'] * 2)
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == FAIL


def test_extract_json_tolerates_preamble() -> None:
    """前面多一句"好的，我来判断"也要能抠出 JSON。"""
    judge = FakeJudge(['好的，我来判断：{"label": "pass", "reason": "ok"}'] * 2)
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == PASS


def test_unparseable_becomes_unknown() -> None:
    """返回纯文本 → unknown，不猜默认值。"""
    judge = FakeJudge(["我觉得这个答案挺好的", "我觉得这个答案挺好的"])
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == UNKNOWN
    assert verdict.first.label == UNKNOWN
    assert "JSON" in verdict.first.reason


def test_unknown_label_becomes_unknown() -> None:
    """JSON 合法但 label 不在 pass/fail 里 → unknown。"""
    judge = FakeJudge(['{"label": "maybe", "reason": "说不准"}'] * 2)
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == UNKNOWN


def test_judge_exception_becomes_unknown() -> None:
    """判官调用抛异常不能让整批判崩。"""
    verdict = judge_twice(BoomJudge(), lambda seed: [], seed=0)
    assert verdict.label == UNKNOWN
    assert "RuntimeError" in verdict.first.reason


def test_two_passes_agree() -> None:
    judge = FakeJudge(['{"label": "pass"}', '{"label": "pass"}'])
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == PASS
    assert verdict.usable


def test_two_fails_agree() -> None:
    judge = FakeJudge(['{"label": "fail"}', '{"label": "fail"}'])
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == FAIL


def test_disagreement_is_conflict() -> None:
    """一次 pass 一次 fail → conflict，不能采信。"""
    judge = FakeJudge(['{"label": "pass"}', '{"label": "fail"}'])
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == CONFLICT
    assert not verdict.usable


def test_one_unknown_is_not_conflict() -> None:
    """一次 unknown 一次 pass → unknown（判官没看懂，不是摇摆）。"""
    judge = FakeJudge(['{"label": "pass"}', "乱码"])
    verdict = judge_twice(judge, lambda seed: [], seed=0)
    assert verdict.label == UNKNOWN


def test_judge_called_twice_with_different_seed() -> None:
    """双评必须真的调两次，而且两次的 seed 不同（位置随机化才有意义）。"""
    seen: list[int] = []

    def build(seed: int) -> list[dict[str, str]]:
        seen.append(seed)
        return [{"role": "user", "content": str(seed)}]

    judge = FakeJudge(['{"label": "pass"}', '{"label": "pass"}'])
    judge_twice(judge, build, seed=5)
    assert seen == [5, 6]
    assert len(judge.calls) == 2


def test_chunk_order_differs_between_seeds() -> None:
    """不同 seed 打乱资料顺序，第一次的顺序不应该必然等于第二次。"""
    chunks = ["甲", "乙", "丙", "丁", "戊", "己"]
    first = build_faithfulness_messages("问题", "答案", chunks, seed=0)[1]["content"]
    second = build_faithfulness_messages("问题", "答案", chunks, seed=1)[1]["content"]
    assert first != second


def test_same_seed_is_deterministic() -> None:
    """同一个 seed 必须给出完全一致的 prompt，否则双评就没法复现。"""
    chunks = ["甲", "乙", "丙"]
    one = build_faithfulness_messages("问题", "答案", chunks, seed=3)[1]["content"]
    two = build_faithfulness_messages("问题", "答案", chunks, seed=3)[1]["content"]
    assert one == two


def test_relevance_messages_contain_question_and_answer() -> None:
    messages = build_relevance_messages("为什么", "因为")
    body = messages[1]["content"]
    assert "为什么" in body
    assert "因为" in body
    assert "label" in body


def test_merge_labels_all_pass() -> None:
    assert merge_labels([PASS, PASS, PASS]) == PASS


def test_merge_labels_any_fail_wins() -> None:
    assert merge_labels([PASS, FAIL, PASS]) == FAIL


def test_merge_labels_all_unknown() -> None:
    assert merge_labels([UNKNOWN, UNKNOWN]) == UNKNOWN


def test_merge_labels_partial_unknown_is_unknown() -> None:
    """有 pass 但也有 unknown → unknown，不能当成 pass。"""
    assert merge_labels([PASS, UNKNOWN]) == UNKNOWN


def test_merge_labels_empty() -> None:
    assert merge_labels([]) == UNKNOWN


def test_verdict_ok_property() -> None:
    assert Verdict(label=PASS).ok
    assert not Verdict(label=FAIL).ok
    assert not Verdict(label=UNKNOWN).ok


def test_dual_verdict_usable() -> None:
    usable = DualVerdict(label=PASS, first=Verdict(PASS), second=Verdict(PASS))
    assert usable.usable
    conflicted = DualVerdict(label=CONFLICT, first=Verdict(PASS), second=Verdict(FAIL))
    assert not conflicted.usable


def test_chunk_numbering_stays_with_content() -> None:
    """资料编号必须钉在内容上，不能跟着打乱后的位置走。

    这是真实踩到的 bug：原实现打乱后从 1 重新编号，导致答案里的 `[2]`
    指向了另一段资料，判官核对错内容，把正确引用判成「张冠李戴」——
    multi_hop 的 faithfulness 因此从 0.9 量级掉到 0.2083。
    """
    chunks = ["甲", "乙", "丙", "丁", "戊"]
    rendered = _format_chunks(chunks, seed=0)
    for position, body in enumerate(chunks, 1):
        assert f"[{position}] {body}" in rendered


def test_chunk_order_still_shuffles() -> None:
    """编号固定了，但展示顺序仍然要被打乱（防位置偏置）。"""
    chunks = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛"]
    first = _format_chunks(chunks, seed=0)
    second = _format_chunks(chunks, seed=1)
    assert first != second


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
