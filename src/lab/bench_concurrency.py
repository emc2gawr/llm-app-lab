"""W1-D2：asyncio 并发 + 同步/异步耗时对比。

要点：
- asyncio.sleep 模拟一次"慢 IO"（真实网络请求/模型调用同理：都是在等，不占 CPU）
- 顺序 await  vs  并发 gather：同样的等待，并发能重叠
- Semaphore 限流：不是并发越多越好，要控制同时打出去的数量
- wait_for 超时、gather(return_exceptions=True) 收集异常

跑法：
    uv run python -m lab.bench_concurrency
"""

from __future__ import annotations

import asyncio
import time
import httpx

N = 20          # 任务总数
DELAY = 0.3     # 每个任务的"耗时"（秒）
LIMIT = 5       # 并发上限


# ---------- 模拟一个慢 IO：真实场景就是一次 HTTP / LLM 调用 ----------
def blocking_io(i: int) -> int:
    """同步阻塞版：time.sleep 会卡住线程，任务之间不能重叠。"""
    time.sleep(DELAY)
    return i


async def async_io(i: int) -> int:
    """真实网络版：向一个慢接口发请求（httpbin 的 delay 端点会真的等 0.3s）。"""
    async with httpx.AsyncClient(timeout=10) as client:   # 每次建 client 仅演示用，正式代码应复用
        r = await client.get("https://httpbin.org/delay/0.3")
        return r.status_code


# ---------- 1) 同步顺序：最慢，一个等一个 ----------
def run_sync(n: int) -> None:
    start = time.perf_counter()
    results = [blocking_io(i) for i in range(n)]
    cost = time.perf_counter() - start
    print(f"[同步顺序]     {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


# ---------- 2) 异步但"顺序 await"：写成 async 也可能很慢 ----------
async def run_async_sequential(n: int) -> None:
    start = time.perf_counter()
    results = [await async_io(i) for i in range(n)]   # 注意：这是顺序等，不是并发！
    cost = time.perf_counter() - start
    print(f"[异步顺序]     {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


# ---------- 3) 异步并发 + Semaphore 限流：最快且不失控 ----------
async def run_async_concurrent(n, limit):
    sem = asyncio.Semaphore(limit)
    async with httpx.AsyncClient(timeout=10) as client:      # client 寿命从这里开始
        async def one(i):
            async with sem:
                r = await client.get("https://httpbin.org/delay/0.3")
                return r.status_code

        start = time.perf_counter()
        results = await asyncio.gather(*(one(i) for i in range(n)))   # 必须在块内 await
        cost = time.perf_counter() - start
    # client 到这里才关闭
    print(f"[异步并发 x{limit}] {n} 个任务，耗时 {cost:.2f}s，完成 {len(results)} 个")


# ---------- 4) wait_for 超时 ----------
async def demo_timeout() -> None:
    try:
        await asyncio.wait_for(async_io(1), timeout=0.1)   # 0.3s 的任务只给 0.1s
        print("[超时] 居然没超时，不对")
    except asyncio.TimeoutError:
        print("[超时] 正确捕获 TimeoutError")


# ---------- 5) gather(return_exceptions=True) 收集异常，而不是一崩全崩 ----------
async def boom() -> int:
    await asyncio.sleep(0.05)
    raise RuntimeError("模拟一个失败任务")


async def demo_exceptions() -> None:
    results = await asyncio.gather(async_io(1), boom(), return_exceptions=True)
    # 结果为 [1, RuntimeError(...)]：失败的任务把异常当"结果"返回，不影响其他任务
    print("[异常] 结果类型：", [type(r).__name__ for r in results])


async def main() -> None:
    run_sync(N)                            # 约 20 × 0.3 = 6s
    await run_async_sequential(N)          # 也约 6s（写法是 async，但顺序等）
    await run_async_concurrent(N, LIMIT)   # 约 20/5 × 0.3 = 1.2s
    await demo_timeout()
    await demo_exceptions()


if __name__ == "__main__":
    asyncio.run(main())