"""D3：LLM-judge，用来自动给生成答案打分。

三个设计（课程要求，也是"判官最低可信"的条件）：

1. **温度 0 + 双评**。单次判定有随机性，判官自己也有偏好。同一条答案判两次，
   两次一致才采纳，不一致记 `conflict` 单独统计 —— 冲突率高说明这把尺子不可用，
   这比分数本身更该先看。
2. **位置随机化**。资料按 seed 打乱顺序再喂给判官，两次评判用不同种子。否则
   判官会系统性偏爱第一条资料（position bias），而切片顺序恰好来自检索排名，
   等于让判官复述检索结果。
3. **只收结构化结论**。要求返回 JSON；解析失败一律记 `unknown`，不猜默认值 ——
   静默兜底会把"判官没看懂"变成"答案没问题"。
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
    """一次判定的结果。`label` 只会是 pass / fail / unknown。"""

    label: str
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.label == PASS


@dataclass(frozen=True, slots=True)
class DualVerdict:
    """双评合并后的结果。

    `label` 可能是 pass / fail / conflict / unknown：
    - 两次都说 pass → pass
    - 两次都说 fail → fail
    - 一次 pass 一次 fail → conflict（判官自己摇摆，不能采信）
    - 任一次解析失败 → unknown
    """

    label: str
    first: Verdict
    second: Verdict

    @property
    def usable(self) -> bool:
        return self.label in (PASS, FAIL)


def _extract_json(text: str) -> dict[str, Any] | None:
    """从模型输出里抠第一个 JSON 对象。

    判官偶尔会多写一句"好的，我来判断"或者包一层 ```json，这里先剥代码块，
    再退化成"第一个 { 到最后一个 }"。
    """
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
    """调一次判官并把它的输出归一成 Verdict。"""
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
    """把资料打乱顺序展示，但编号钉在内容上。

    顺序随机是故意的：防止判官偏爱第一条。但编号不能跟着位置走 ——
    答案正文里的 `[3]` 指的是原顺序的第 3 条，重新编号会让判官核对错资料，
    把正确的引用误判成「张冠李戴」。
    """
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
    """同一个判定跑两次，第二次换一个资料顺序。

    `build` 是个可调用对象，签名 `build(seed) -> messages`。要求两次都真的跑一遍
    而不是复用一次的结果 —— 位置随机化的意义就在于两次看到的东西不一样。
    """
    first = _ask(client, build(seed))
    second = _ask(client, build(seed + 1))
    if first.label == UNKNOWN or second.label == UNKNOWN:
        return DualVerdict(label=UNKNOWN, first=first, second=second)
    if first.label == second.label:
        return DualVerdict(label=first.label, first=first, second=second)
    return DualVerdict(label=CONFLICT, first=first, second=second)


def merge_labels(labels: Sequence[str]) -> str:
    """把一组双评标签合成一个总数：全 pass 才 pass，有 fail 就是 fail。"""
    usable = [label for label in labels if label in (PASS, FAIL)]
    if not usable:
        return UNKNOWN
    if FAIL in usable:
        return FAIL
    if len(usable) < len(labels):
        return UNKNOWN
    return PASS
