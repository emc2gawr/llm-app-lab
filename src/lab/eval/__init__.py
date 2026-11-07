"""W6 评测：数据集加载、检索指标、基线跑批。

这一层只放**能在 CI 里跑的东西**（纯函数 + 薄编排），真正连库连 API 的
批量执行在 `scripts/eval_retrieval.py`。这么分的理由：评测代码要是落在
`eval/` 这种仓库根目录下，就会掉出 `mypy files=["src","tests"]`、
`coverage source=["src/lab"]`、`check.sh` 的 ruff 范围三件套，等于给自己
开了个不受门禁管的飞地。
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
