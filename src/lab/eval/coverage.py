"""跨 `chunk_size` 可比的覆盖率：gold 正文被 top-k 检索正文覆盖了多少，单位是整句/表格行。
gold 切片 id 随重灌索引重排，故比对快照正文 `eval/gold_snapshot.json`（`scripts/snapshot_gold.py` 生成）。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

#: 要点片段最小长度：12 以上才不易被多片首尾相接拼出；更短的（"合计"、"| --- |"）到处能撞上，会让覆盖率虚高。
MIN_UNIT_CHARS = 12

#: 句末标点；表格行天然不含它们，整行成一个片段。
_SENTENCE_SPLIT = re.compile(r"[。！？；;!?]")

#: 归一化要抹掉的空白（含全角空格）。
_WHITESPACE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """抹掉全部空白（含全角空格）；切片边界一变空白位置就变，比对前必须归一化。"""
    return _WHITESPACE.sub("", text)


def _is_table_separator(unit: str) -> bool:
    """判断是否 markdown 表格分隔行（`| --- |`）；它没有语义，留在分母里会让覆盖率虚高。"""
    stripped = unit.strip()
    return bool(stripped) and set(stripped) <= set("|-: ")


def split_units(text: str, *, min_chars: int = MIN_UNIT_CHARS) -> tuple[str, ...]:
    """把 gold 正文拆成可独立比对的片段：先按行（表格行/列表项），再按句末标点；归一化、去重、丢掉过短的与表格分隔行。"""
    units: list[str] = []
    for line in text.splitlines():
        for piece in _SENTENCE_SPLIT.split(line):
            unit = normalize(piece)
            if len(unit) >= min_chars and not _is_table_separator(unit):
                units.append(unit)
    return tuple(dict.fromkeys(units))


def coverage_ratio(gold_text: str, retrieved: Sequence[str]) -> float:
    """gold 正文里有多少比例的片段出现在检索正文里（0.0~1.0）；拆不出片段时返回 0.0，调用方应把该题剔出分母。"""
    units = split_units(gold_text)
    if not units:
        return 0.0
    haystack = "".join(normalize(text) for text in retrieved)
    if not haystack:
        return 0.0
    covered = sum(1 for unit in units if unit in haystack)
    return covered / len(units)


@dataclass(frozen=True, slots=True)
class ContentMetrics:
    """某个 k 上的覆盖率指标；`n` 是参与计算的题数（已排除无 gold 题）。"""

    k: int
    n: int
    #: 覆盖率 ≥ `hit_floor` 的题占多少 —— 对应基于 id 的 Hit@k。
    hit: float
    #: 平均覆盖率 —— 对应基于 id 的 Recall@k。
    recall: float


def summarize_content(
    pairs: Sequence[tuple[str, Sequence[str]]],
    *,
    ks: Sequence[int] = (1, 5, 10),
    hit_floor: float = 0.5,
) -> dict[int, ContentMetrics]:
    """把 (gold 正文, 按名次排好的检索正文) 算成每个 k 上的覆盖率；gold 为空白的题跳过。"""
    usable = [(gold, list(texts)) for gold, texts in pairs if gold.strip()]
    out: dict[int, ContentMetrics] = {}
    for k in ks:
        if not usable:
            out[k] = ContentMetrics(k=k, n=0, hit=0.0, recall=0.0)
            continue
        ratios = [coverage_ratio(gold, texts[:k]) for gold, texts in usable]
        count = len(ratios)
        out[k] = ContentMetrics(
            k=k,
            n=count,
            hit=sum(1 for value in ratios if value >= hit_floor) / count,
            recall=sum(ratios) / count,
        )
    return out
