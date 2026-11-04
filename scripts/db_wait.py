"""W4-D1：等到 Postgres 真的能接受查询（幂等，最多等 ~30s）。

为什么需要它：`docker compose up -d postgres` 返回 0 只代表容器起来了，
`pg_isready` 也可能在"已经在 listen、但还没准备好接受连接"的瞬间返回 0。
`alembic upgrade head` 撞上这个时间差，报的是一个和真因（还差 200ms）无关的错误。
"""

from __future__ import annotations

import asyncio
import sys
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from lab.core.config import get_settings

MAX_ATTEMPTS = 15
DELAY_S = 2.0
CONNECT_TIMEOUT_S = 3


async def _probe(url: str) -> None:
    # 单独建一个短命 engine：探活不需要连接池，也不该污染进程级单例。
    engine = create_async_engine(url, connect_args={"connect_timeout": CONNECT_TIMEOUT_S})
    try:
        async with engine.connect() as connection:
            await connection.execute(text("select 1"))
    finally:
        await engine.dispose()


async def main() -> int:
    url = get_settings().database_url
    # 打印时把凭据抹掉：日志里不该出现密码
    print(f"      等待数据库就绪：{url.split('@')[-1]}")
    started = time.perf_counter()
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            await _probe(url)
        except Exception as exc:  # noqa: BLE001 - 连不上就重试，异常类型不重要
            last_error = exc
            print(f"      第 {attempt}/{MAX_ATTEMPTS} 次没连上，{DELAY_S:.0f}s 后重试")
            await asyncio.sleep(DELAY_S)
            continue
        elapsed_ms = (time.perf_counter() - started) * 1000
        print(f"      OK：第 {attempt} 次连上，累计等待 {elapsed_ms:.0f}ms")
        return 0
    print(f"!! 数据库 {MAX_ATTEMPTS} 次都没连上，最后一次错误：{last_error}")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
