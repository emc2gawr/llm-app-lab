"""async engine / session 的创建与释放：engine 进程级单例，`expire_on_commit=False`。

每请求建 engine 等于建一个池（`too many clients`）；commit 后读属性会隐式 IO（async 下抛 `MissingGreenlet`）；`get_session()` 不 commit。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from lab.core.config import get_settings


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """进程级唯一的 async engine。`create_async_engine` 只是构造对象，第一次执行 SQL 才建连接，
    所以单测 import / 调用它不需要数据库在跑。
    """
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        # pool_pre_ping：取连接前先探活，自动替换容器重启 / 网络抖动留下的死连接，
        # 而不是让第一个请求吃到 "server closed the connection"。
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        echo=False,
    )


@lru_cache(maxsize=1)
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """session 工厂。`autoflush=False` 是为了让 flush 时机可预测（显式调用才落 SQL）。"""
    return async_sessionmaker(
        get_engine(),
        expire_on_commit=False,
        autoflush=False,
    )


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：借一个 session、用完关掉，**不提交、不回滚**（事务语义交给调用方）。"""
    async with get_sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    """释放连接池；先确认缓存里真的建过 engine —— 不能因为进程没碰过数据库就顺手造一个。"""
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()
