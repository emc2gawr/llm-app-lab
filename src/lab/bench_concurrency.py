"""asyncio 并发演示：顺序 await vs gather、Semaphore 限流、wait_for 超时、收集异常。

跑法: uv run python -m lab.bench_concurrency"""

from __future__ import annotations

import asyncio
import time

import httpx

N = 20  # 任务总数
DELAY = 0.3  # 每个任务的"耗时"（秒）
LIMIT = 5  # 并发上限


def blocking_io(i: int) -> int:
    """同步阻塞版：time.sleep 会卡住线程，任务之间不能重叠。"""
    time.sleep(DELAY)
    return i


async def async_io(i: int) -> int:
    """真实网络版：向一个慢接口发请求（httpbin 的 delay 端点会真的等 0.3s）。"""
    async with httpx.AsyncClient(timeout=10) as client:  # 每次建 client 仅演示用，正式代码应复用
        r = await client.get("https://httpbin.org/delay/0.3")
        return r.status_code


def run_sync(n: int) -> None:
    start = time.perf_counter()
    results = [blocking_io(i) for i in range(n)]
    cost = time.perf_counter() - start
    print(f"[同步顺序]     {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


async def run_async_sequential(n: int) -> None:
    start = time.perf_counter()
    results = [await async_io(i) for i in range(n)]  # 注意：这是顺序等，不是并发！
    cost = time.perf_counter() - start
    print(f"[异步顺序]     {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


async def run_async_concurrent(n: int, limit: int) -> None:
    sem = asyncio.Semaphore(limit)
    async with httpx.AsyncClient(timeout=10) as client:

        async def one(i: int) -> int:
            async with sem:
                r = await client.get("https://httpbin.org/delay/0.3")
                return r.status_code

        start = time.perf_counter()
        results = await asyncio.gather(*(one(i) for i in range(n)))  # 必须在块内 await
        cost = time.perf_counter() - start
    print(f"[异步并发 x{limit}] {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


async def demo_timeout() -> None:
    try:
        await asyncio.wait_for(async_io(1), timeout=0.1)  # 0.3s 的任务只给 0.1s
        print("[超时] 居然没超时，不对")
    except TimeoutError:
        print("[超时] 正确捕获 TimeoutError")


async def boom() -> int:
    await asyncio.sleep(0.05)
    raise RuntimeError("模拟一个失败任务")


async def demo_exceptions() -> None:
    results = await asyncio.gather(async_io(1), boom(), return_exceptions=True)
    # 结果为 [1, RuntimeError(...)]：失败的任务把异常当"结果"返回，不影响其他任务
    print("[异常] 结果类型：", [type(r).__name__ for r in results])


async def main() -> None:
    run_sync(N)  # 约 20 × 0.3 = 6s
    await run_async_sequential(N)  # 也约 6s（写法是 async，但顺序等）
    await run_async_concurrent(N, LIMIT)  # 约 20/5 × 0.3 = 1.2s
    await demo_timeout()
    await demo_exceptions()


if __name__ == "__main__":
    asyncio.run(main())
