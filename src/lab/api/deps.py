"""W2-D1：FastAPI 依赖注入。

`get_client()` 用 `lru_cache` 做成进程级单例，原因：
- 复用 httpx 连接池（每次新建 client 都要重新建 TLS，慢）；
- 成本累计（`total_cost_usd`）不会因为每个请求都 new 一个 client 而归零。

测试时不需要真读 `.env`、也不发网络请求：
`app.dependency_overrides[get_client] = lambda: fake_client`
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from lab.core.client import LLMClient


@lru_cache(maxsize=1)
def get_client() -> LLMClient:
    """构造（并缓存）默认 LLMClient。"""
    return LLMClient.from_env()


# 路由参数直接写 `client: ClientDep`，不用每个路由重复 Depends(get_client)
ClientDep = Annotated[LLMClient, Depends(get_client)]
