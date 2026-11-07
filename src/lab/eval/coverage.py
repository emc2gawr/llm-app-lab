"""跨 `chunk_size` 可比的指标：用「gold 正文被覆盖了多少」代替「gold 切片 id 命中了吗」。

为什么必须换口径：D4 要换 `chunk_size` 重灌索引，重灌后 `chunk_id` 全部重排，
`eval/dataset.jsonl` 里记的 gold 切片 id 会指向别的内容。这时候按 id 算 Recall
得到的数字既不是 0 也不对 —— 是最难查的那种错：它看起来很正常。

替代口径：把每条题 gold 切片的正文存成快照（`eval/gold_snapshot.json`，由
`scripts/snapshot_gold.py` 在 400 token 那套切片还存在时生成），评测时算
「top-k 检索回来的切片覆盖了快照里多少内容」。

计量单位是**句子/表格行**，不是字符。理由：切片边界变了以后，一个完整的句子
可能被切到两个相邻切片里；两片都被召回时，拼起来仍然覆盖了这个句子 —— 这正是
换 `chunk_size` 之后应该算对的情况，按字符算会低估它。

已知的假阳性风险：把多片正文直接首尾相接，理论上能拼出原文里并不相邻的句子。
所以 `min_chars` 默认取 12 —— 越长的片段越不可能凭空拼出来。这个风险在报告里
要写清楚，它是这套口径唯一的软肋。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

#: 要点片段的最小长度（归一化后的字符数）。短于它的片段（"合计"、"| --- |"）
#: 在任意正文里都能撞上，留在分母里只会让覆盖率虚高。
MIN_UNIT_CHARS = 12

#: 句末标点：中英混排的语料里这五种就够。表格行天然不含它们，整行成一个片段。
_SENTENCE_SPLIT = re.compile(r"[。！？；;!?]")

#: 归一化时要抹掉的空白（含全角空格）。
_WHITESPACE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """抹掉全部空白。切片边界一变，空白的位置就跟着变，比对前必须抹掉。"""
    return _WHITESPACE.sub("", text)


def _is_table_separator(unit: str) -> bool:
    """判断一个片段是不是 markdown 表格的分隔行（`| --- | --- |`）。

    它归一化后能凑够 12 个字符，但没有任何语义 —— 留在分母里等于白送覆盖率。
    """
    stripped = unit.strip()
    return bool(stripped) and set(stripped) <= set("|-: ")


def split_units(text: str, *, min_chars: int = MIN_UNIT_CHARS) -> tuple[str, ...]:
    """把一段 gold 正文拆成可独立比对的片段，保持首次出现的顺序。

    先按行拆（表格行、列表项天然是一行），再按句末标点拆（正文段落）。
    拆完归一化、去重、丢掉过短的和表格分隔行。
    """
    units: list[str] = []
    for line in text.splitlines():
        for piece in _SENTENCE_SPLIT.split(line):
            unit = normalize(piece)
            if len(unit) >= min_chars and not _is_table_separator(unit):
                units.append(unit)
    return tuple(dict.fromkeys(units))


def coverage_ratio(gold_text: str, retrieved: Sequence[str]) -> float:
    """gold 正文里有多少比例的片段被检索回来的正文覆盖。

    返回 0.0 ~ 1.0。gold 一个可用片段都拆不出来时返回 0.0 —— 调用方应该把
    这种题从分母里剔掉（`no_answer` 题本来就没有 gold，走不到这里）。
    """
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
    """某个 k 上的覆盖率指标。`n` 是参与计算的题数（已排除无 gold 的题）。"""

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
    """把「(gold 正文, 排序好的检索正文)」算成每个 k 上的覆盖率指标。

    `pairs` 里的检索正文要按名次排好，函数按 k 切片。gold 为空白的题跳过。
    """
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
