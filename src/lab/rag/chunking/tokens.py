"""token 估算的实现在 `lab.core.tokens`，这里只做转出。

`lab.agent.compaction` 与切片共用同一份口径：两份实现漂移会表现为预算误判。
"""

from lab.core.tokens import TokenCounter, estimate_tokens, heuristic_counter

__all__ = ["TokenCounter", "estimate_tokens", "heuristic_counter"]
