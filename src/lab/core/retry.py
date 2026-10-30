"""W1-D5：重试策略。

核心决策（见 PATTERNS.md 第 4 节）：
- 只重试「可重试异常」白名单：超时 / 429 / 5xx
- 401 / 400 / 404 这种重试也没用的错误，直接抛
- 指数退避 + jitter，避免多客户端同时打爆下游
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from lab.core.errors import (
    ProviderConnectionError,
    ProviderServerError,
    ProviderTimeoutError,
    RateLimitError,
)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: bool = True
    retry_on: tuple[type[Exception], ...] = (
        ProviderTimeoutError,
        RateLimitError,
        ProviderServerError,
        ProviderConnectionError,
    )

    def delay_for(self, attempt: int) -> float:
        """第 attempt 次失败后的等待时间：0.5s、1s、2s… 上限 max_delay。"""
        delay = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        return random.uniform(0, delay) if self.jitter else delay


def call_with_retry[T](fn: Callable[[], T], policy: RetryPolicy | None = None) -> tuple[T, int]:
    """执行 fn，最多 policy.max_attempts 次；返回 (结果, 实际尝试次数)。"""
    p = policy or RetryPolicy()
    if p.max_attempts < 1:
        raise ValueError("max_attempts 必须 >= 1")

    last_exc: Exception | None = None
    for attempt in range(1, p.max_attempts + 1):
        try:
            return fn(), attempt
        except p.retry_on as exc:
            last_exc = exc
            if attempt >= p.max_attempts:
                raise
            time.sleep(p.delay_for(attempt))

    assert last_exc is not None  # 理论上不可达
    raise last_exc
