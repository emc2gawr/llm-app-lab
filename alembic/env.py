"""W4-D1：Alembic 运行环境（async 版）。

三个职责：
1. 从 Settings 拿 DSN —— 密码不进 git；
2. 把 `Base.metadata` 交给 autogenerate —— 必须先 import models 让表注册进来，
   否则 autogenerate 会认为"有空表要删"，生成一份 DROP TABLE 的迁移（经典事故）；
3. offline 模式只打印 SQL，online 模式用 async engine 跑。

为什么是 async：整个应用都是 async（FastAPI + asyncpg/psycopg3），
如果迁移用同步 engine，就得同时维护两套 DSN（`postgresql://` 和 `postgresql+psycopg://`），
这两套 DSN 迟早会不一致——而不一致的后果是"迁移跑在了错误的库上"。
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from lab.core.config import get_settings
from lab.db import models  # noqa: F401  # 只为把四张表注册进 Base.metadata
from lab.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    """DSN 优先级：`alembic -x db_url=...` > 环境变量 / .env 的 DATABASE_URL。

    留 -x 覆写是为了 CI：流水线里的数据库是 service container，
    地址和本地不同，用一个命令行参数改掉比改环境变量更显式。
    """
    override = context.get_x_argument(as_dictionary=True).get("db_url")
    return override or get_settings().database_url


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    """offline / online 唯一的配置入口。

    `compare_type=True`：列类型变了（比如 varchar(16)→text）也能被 autogenerate 发现。
    默认关着，是因为它偶尔产生假阳性；我们这里只有手写 DDL，开了更安全。
    """
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        compare_type=True,
        literal_binds=connection is None,
        dialect_opts={"paramstyle": "named"} if connection is None else {},
    )


def run_migrations_offline() -> None:
    _configure(url=_database_url())
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    # NullPool：迁移是一次性短命进程，不需要连接池，也不需要把池留给别人。
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


config.set_main_option("sqlalchemy.url", _database_url())

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
