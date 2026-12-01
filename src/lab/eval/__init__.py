"""W6 评测：数据集加载、检索指标、badcase 归因、生成判官。
只放纯函数与薄编排（CI 可跑）；连库/HTTP 的跑批在 `scripts/eval_retrieval.py`。
"""

from __future__ import annotations

from lab.eval.dataset import DatasetError, EvalCase, load_dataset, validate_cases
from lab.eval.metrics import Metrics, hit_at_k, recall_at_k, reciprocal_rank, summarize
from lab.eval.runner import MODES, Badcase, ModeRanking, ModeSpec, attribute_badcases, run_eval

__all__ = [
    "MODES",
    "Badcase",
    "DatasetError",
    "EvalCase",
    "Metrics",
    "ModeRanking",
    "ModeSpec",
    "attribute_badcases",
    "hit_at_k",
    "load_dataset",
    "recall_at_k",
    "reciprocal_rank",
    "run_eval",
    "summarize",
    "validate_cases",
]
