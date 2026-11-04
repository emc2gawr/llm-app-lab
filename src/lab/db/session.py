"""W4-D1：async engine / session 的创建与释放。

三条约定，每条背后都有一个具体的坑：

1. **engine 是进程级单例**（`lru_cache`），不是每次请求建一个。
   async engine 自己维护连接池，每个请求建一个 engine 等于每个请求建一个池，
   并发一上来连接数会指数级膨胀，然后 Postgres 报 `too many clients`。
2. **`expire_on_commit=False`**。默认 True 时，commit 之后再读对象属性会触发一次隐式
   数据库往返；在 async 上下文里这次 IO 会抛 `MissingGreenlet`，而且通常是在
   "把 ORM 对象序列化成响应体"那一步才炸，栈里看不出真正的原因。
3. **`get_session()` 不 commit**。事务边界由调用方用 `async with session.begin():` 显式控制。
   依赖里偷偷 commit，会写出"接口报错但数据已落库"或者"半截写入"这类查不出来 bug。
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
    """进程级唯一的 async engine。

    注意 `create_async_engine` 只是构造对象，**不会连数据库**——真正建连接发生在第一次
    执行 SQL 时。所以单元测试 import 这个模块、调用这个函数，都不需要数据库在跑。
    """
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        # pool_pre_ping：从池里取出连接前先探活。容器重启 / 网络抖动留下的死连接
        # 会被自动替换成新连接，而不是让第一个请求吃到 "server closed the connection"。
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
    """FastAPI 依赖（M7 接进路由时才真正用到）。

    只负责"借一个 session、用完关掉"，**不提交、不回滚**：事务语义交给调用方，
    这样"读接口"和"写接口"能各自决定边界。
    """
    async with get_sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    """进程退出时释放连接池（M7 会挂到 FastAPI 的 lifespan 上）。

    先确认缓存里**真的建过** engine 再释放：`dispose_engine()` 不能因为"这个进程
    压根没碰过数据库"就顺手造一个 engine 出来——那会白白连一次数据库。
    """
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()
