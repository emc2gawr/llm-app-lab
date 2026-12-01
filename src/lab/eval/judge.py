"""LLM 判官：温度 0 + 双评（不一致记 `conflict`）、资料顺序随机化防位置偏见、只收结构化 JSON。
解析失败一律记 `unknown`，不猜默认值 —— 静默兜底会把「判官没看懂」变成「答案没问题」。
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

#: 判官只吃这一组标签，调用方不用关心它返回了什么自然语言。
PASS = "pass"
FAIL = "fail"
UNKNOWN = "unknown"
CONFLICT = "conflict"

JUDGE_SYSTEM_PROMPT = (
    "你是一个严格的事实核查员。只依据用户给出的材料判断，不引入外部知识。\n"
    "只输出一个 JSON 对象，不要输出解释段落、不要用 markdown 代码块。"
)


class JudgeClient(Protocol):
    """判官只需要 `complete` 一个方法，测试里可以塞假客户端。"""

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = ...,
        max_tokens: int | None = ...,
        response_format: dict[str, Any] | None = ...,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class Verdict:
    """一次判定的结果；`label` 只会是 pass / fail / unknown。"""

    label: str
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.label == PASS


@dataclass(frozen=True, slots=True)
class DualVerdict:
    """双评合并：两次同向才采纳，一 pass 一 fail 记 `conflict`，任一次解析失败记 `unknown`。"""

    label: str
    first: Verdict
    second: Verdict

    @property
    def usable(self) -> bool:
        return self.label in (PASS, FAIL)


def _extract_json(text: str) -> dict[str, Any] | None:
    """从模型输出里抠第一个 JSON 对象：先剥 ``` 代码块，再取第一个 { 到最后一个 }。"""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
        stripped = "\n".join(lines).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(stripped[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _ask(client: JudgeClient, messages: list[dict[str, str]]) -> Verdict:
    try:
        result = client.complete(messages, temperature=0.0, max_tokens=200)
    except Exception as exc:  # noqa: BLE001 - 判官失败不该让整批跑挂
        return Verdict(label=UNKNOWN, reason=f"判官调用失败：{type(exc).__name__}")
    payload = _extract_json(str(getattr(result, "content", "") or ""))
    if payload is None:
        return Verdict(label=UNKNOWN, reason="判官没有返回可解析的 JSON")
    raw = str(payload.get("label", "")).strip().lower()
    reason = str(payload.get("reason", "")).strip()
    if raw in (PASS, FAIL):
        return Verdict(label=raw, reason=reason)
    return Verdict(label=UNKNOWN, reason=f"判官返回了未知标签 {raw!r}")


def _format_chunks(chunks: Sequence[str], *, seed: int) -> str:
    """按 seed 打乱资料展示顺序；编号仍钉在原顺序上 —— 答案里的 `[3]` 指原第 3 条，重新编号会让判官核对错资料。"""
    order = list(range(len(chunks)))
    random.Random(seed).shuffle(order)
    return "\n\n".join(f"[{position + 1}] {chunks[position]}" for position in order)


def build_faithfulness_messages(
    question: str,
    answer: str,
    chunks: Sequence[str],
    *,
    seed: int,
) -> list[dict[str, str]]:
    """构造事实核查消息（资料已打乱，要求只输出 JSON）。"""
    body = (
        f"【资料】（顺序已打乱，编号与资料本身无关）\n{_format_chunks(chunks, seed=seed)}\n\n"
        f"【问题】\n{question}\n\n"
        f"【待核查的答案】\n{answer}\n\n"
        "请判断：答案里每一句事实性陈述，是否都能在【资料】里找到依据？\n"
        '- 全部有依据，或明确说明资料不足：label = "pass"\n'
        '- 有任何一句在资料里找不到（编造数字、张冠李戴、把推测说成事实）：label = "fail"\n'
        '只输出 JSON：{"label": "pass" 或 "fail", "reason": "一句话指出哪句没有依据"}'
    )
    return [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": body},
    ]


def build_relevance_messages(question: str, answer: str) -> list[dict[str, str]]:
    """构造切题判官消息（只看是否回答所问，不看对错）。"""
    body = (
        f"【问题】\n{question}\n\n"
        f"【答案】\n{answer}\n\n"
        "请判断这个答案有没有真正回答问题（只看切题，不看对错）：\n"
        '- 直接回答了问题所问：label = "pass"\n'
        '- 答非所问、只答了一部分、或绕开问题谈别的：label = "fail"\n'
        '只输出 JSON：{"label": "pass" 或 "fail", "reason": "一句话理由"}'
    )
    return [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": body},
    ]


def build_citation_messages(claim: str, chunk: str) -> list[dict[str, str]]:
    """构造引用支持度消息（这段原文是否支持这条陈述）。"""
    body = (
        f"【被引用的原文】\n{chunk}\n\n"
        f"【答案里的陈述】\n{claim}\n\n"
        "请判断：这段原文是否支持这条陈述？\n"
        '- 支持（陈述可以从这段原文读出来）：label = "pass"\n'
        '- 不支持（原文没提、或说的是相反的事）：label = "fail"\n'
        '只输出 JSON：{"label": "pass" 或 "fail", "reason": "一句话理由"}'
    )
    return [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": body},
    ]


def judge_twice(
    client: JudgeClient,
    build: Callable[[int], list[dict[str, str]]],
    *,
    seed: int = 0,
) -> DualVerdict:
    """同一判定用 seed 与 seed+1 各跑一遍（资料顺序不同，不复用结果），合并规则见 `DualVerdict`；
    `build` 签名是 `build(seed) -> messages`。
    """
    first = _ask(client, build(seed))
    second = _ask(client, build(seed + 1))
    if first.label == UNKNOWN or second.label == UNKNOWN:
        return DualVerdict(label=UNKNOWN, first=first, second=second)
    if first.label == second.label:
        return DualVerdict(label=first.label, first=first, second=second)
    return DualVerdict(label=CONFLICT, first=first, second=second)


def merge_labels(labels: Sequence[str]) -> str:
    """把一组双评标签合成一个：全 pass 才 pass，有 fail 就是 fail，有 unknown 即 unknown。"""
    usable = [label for label in labels if label in (PASS, FAIL)]
    if not usable:
        return UNKNOWN
    if FAIL in usable:
        return FAIL
    if len(usable) < len(labels):
        return UNKNOWN
    return PASS
