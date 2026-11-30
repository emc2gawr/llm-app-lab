"""W2-D1 / W3-D2：FastAPI 依赖注入。

两个进程级单例：

- `get_client()`：复用 httpx 连接池，并保留 `total_cost_usd` 累计；
- `get_usage_ledger()`：按请求累计 token / 成本，供 `/admin/usage` 查询。

测试时不需要真读 `.env`、也不发网络请求：
`app.dependency_overrides[get_client] = lambda: fake_client`
`app.dependency_overrides[get_usage_ledger] = lambda: UsageLedger()`
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from lab.core.client import LLMClient
from lab.core.usage import UsageLedger


@lru_cache(maxsize=1)
def get_client() -> LLMClient:
    """构造（并缓存）默认 LLMClient。"""
    return LLMClient.from_providers()


@lru_cache(maxsize=1)
def get_usage_ledger() -> UsageLedger:
    """构造（并缓存）默认用量账本；进程内共享。"""
    return UsageLedger()


# 路由参数直接写 `client: ClientDep`，不用每个路由重复 Depends(get_client)
ClientDep = Annotated[LLMClient, Depends(get_client)]

# 用量账本同理；测试可覆盖成独立实例，避免用例之间互相污染。
UsageLedgerDep = Annotated[UsageLedger, Depends(get_usage_ledger)]
