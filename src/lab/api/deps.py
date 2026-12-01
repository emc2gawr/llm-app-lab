"""FastAPI 依赖注入：进程级单例 `get_client()` / `get_usage_ledger()`。
测试用 `app.dependency_overrides` 换成假客户端与独立账本。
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


ClientDep = Annotated[LLMClient, Depends(get_client)]

UsageLedgerDep = Annotated[UsageLedger, Depends(get_usage_ledger)]
