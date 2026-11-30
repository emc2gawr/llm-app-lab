"""W3-D2：按请求记录 token 用量与成本。

W2 的响应里已经有 `usage`，但那是“这一条响应”的快照；
要回答“服务跑了一天一共花了多少钱、哪个模型最贵”，需要一个
进程级累加器。`UsageLedger` 就是这个累加器：

- 线程安全：FastAPI 的同步路由跑在线程池里，多个请求会并发写；
- 内存有界：`recent` 只保留最近 N 条，避免长期运行撑爆内存；
- 记录即日志：每次成功调用打一行 key=value 结构化日志，带 request_id。

边界：
- 非流式与流式都记账。流式靠 provider 的 `stream_options.include_usage`
  在最后一帧取 usage；客户端中途断开时拿不到，那一次就不记（不估算、不猜）；
- 一个请求重试多次时有几行就记几行（`request_id` 相同，看上一条说明）；
- 进程重启归零；W3 后续会把明细落 Postgres，而不是现在假装它是持久化。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from lab import usage_store
from lab.core.cost import is_priced
from lab.core.logging import get_logger

logger = get_logger("lab.core.usage")

# 最近记录上限：够排查问题即可，长期统计看累加值。
_MAX_RECENT = 1000


@dataclass(frozen=True)
class UsageRecord:
    """一次成功模型调用的用量快照。"""

    request_id: str | None
    route: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cost_usd: float
    latency_ms: int
    #: 这条记录**被记下来的时刻**（`time.time()`）。有默认值，所以四个构造点
    #: （聊天、流式、抽取、ask）全是关键字参数，一行都不用改。
    #:
    #: 语义要注意：**流式那条是「收尾」时刻**，不是首字时刻 ——
    #: `stream_options.include_usage` 要到最后一帧才把 usage 送过来，在那之前
    #: 我们既不知道 tokens 也不知道成本，只能等。所以相邻两条记录的
    #: `created_at` 差**不是**吞吐量，单次请求的快慢要看 `latency_ms`。
    #: 这个字段的用途是「按时间轴对齐日志/指标」与「界面显示相对时间」。
    created_at: float = field(default_factory=time.time)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_tokens"] = self.total_tokens
        # 成本很小，保留 10 位小数，避免 JSON 里被截成 0。
        data["cost_usd"] = round(self.cost_usd, 10)
        # 成本从哪来，和 `by_model` 桶用同一个判断，避免同一页两张表口径不一致。
        data["cost_source"] = (
            "price_table" if is_priced(f"{self.provider}/{self.model}") else "none"
        )
        return data


class UsageLedger:
    """线程安全的进程内用量账本。

    它只负责“记账”，不负责“计价”：成本由 `core/cost.py` 算好后传进来。
    这样价格表和聚合逻辑解耦，测试也能直接构造任意金额。
    """

    def __init__(self, *, max_recent: int = _MAX_RECENT) -> None:
        if max_recent < 1:
            raise ValueError("max_recent 必须大于等于 1")
        self._lock = threading.Lock()
        self._recent: deque[UsageRecord] = deque(maxlen=max_recent)
        self._requests = 0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._cached_tokens = 0
        self._cost_usd = 0.0
        self._by_model: dict[str, dict[str, Any]] = {}

    def record(self, record: UsageRecord) -> None:
        """记一次成功调用；同时打一行带 request_id 的结构化日志。"""
        with self._lock:
            self._requests += 1
            self._prompt_tokens += record.prompt_tokens
            self._completion_tokens += record.completion_tokens
            self._cached_tokens += record.cached_tokens
            self._cost_usd += record.cost_usd
            self._recent.append(record)

            bucket = self._by_model.setdefault(
                record.model,
                {
                    "requests": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                    "cost_usd": 0.0,
                    "cost_source": "none",
                },
            )
            bucket["requests"] = int(bucket["requests"]) + 1
            bucket["prompt_tokens"] = int(bucket["prompt_tokens"]) + record.prompt_tokens
            bucket["completion_tokens"] = (
                int(bucket["completion_tokens"]) + record.completion_tokens
            )
            bucket["cached_tokens"] = int(bucket["cached_tokens"]) + record.cached_tokens
            bucket["cost_usd"] = float(bucket["cost_usd"]) + record.cost_usd
            # 价格来源：只要有一次请求的模型在价格表里，这个桶就算「有价」。
            # 用价格表判断而不是用 `cost_usd > 0`：0.000000 既可能是「没价格」
            # 也可能是「tokens 太少」，但界面需要区分这两件事。
            if is_priced(f"{record.provider}/{record.model}"):
                bucket["cost_source"] = "price_table"

        # 放在锁外：日志 I/O 不应阻塞其他请求记账。
        # message 保留人读文本；extra 提供机器可检索的字段，JSON 模式下会平铺到顶层。
        logger.info(
            "llm_usage request_id=%s route=%s model=%s provider=%s "
            "prompt_tokens=%d completion_tokens=%d cached_tokens=%d "
            "total_tokens=%d cost_usd=%.10f latency_ms=%d",
            record.request_id,
            record.route,
            record.model,
            record.provider,
            record.prompt_tokens,
            record.completion_tokens,
            record.cached_tokens,
            record.total_tokens,
            record.cost_usd,
            record.latency_ms,
            extra={
                "event": "llm_usage",
                "request_id": record.request_id,
                "route": record.route,
                "model": record.model,
                "provider": record.provider,
                "prompt_tokens": record.prompt_tokens,
                "completion_tokens": record.completion_tokens,
                "cached_tokens": record.cached_tokens,
                "total_tokens": record.total_tokens,
                "cost_usd": round(record.cost_usd, 10),
                "latency_ms": record.latency_ms,
            },
        )

        # 落盘（D1）：进程内账本只回答「这个进程现在干了多少活」，
        # 重启就归零；日志页要的是跨重启的历史，所以这里旁路写 SQLite。
        # `usage_store.record` 自己吞异常 —— 历史写不进去不能让聊天失败。
        usage_store.record(record)

    def snapshot(self, *, recent: int = 20) -> dict[str, Any]:
        """返回累计值 + 最近 N 条明细；`recent=0` 时不返回明细。"""
        with self._lock:
            recent_items = list(self._recent)[-recent:] if recent > 0 else []
            by_model = {
                model: {
                    **bucket,
                    "cost_usd": round(float(bucket["cost_usd"]), 10),
                    # 成本从哪来（`price_table` / `none`）在 `record()` 里按价格表
                    # 写好存在桶里，这里只负责透出；界面靠它区分「$0」和「没收录」。
                    "cost_source": bucket.get("cost_source", "none"),
                }
                for model, bucket in self._by_model.items()
            }
            return {
                "requests": self._requests,
                "prompt_tokens": self._prompt_tokens,
                "completion_tokens": self._completion_tokens,
                "cached_tokens": self._cached_tokens,
                "total_tokens": self._prompt_tokens + self._completion_tokens,
                "cost_usd": round(self._cost_usd, 10),
                "by_model": by_model,
                "recent": [record.to_dict() for record in recent_items],
            }

    def reset(self) -> None:
        """清空账本；主要给测试和本地调试用。"""
        with self._lock:
            self._recent.clear()
            self._requests = 0
            self._prompt_tokens = 0
            self._completion_tokens = 0
            self._cached_tokens = 0
            self._cost_usd = 0.0
            self._by_model.clear()
