"""W1-D4：异步测试示例（pytest-asyncio，asyncio_mode=auto 时无需手写 marker）。

验证一个核心事实：gather 能把并发的等待重叠起来，总耗时远小于串行相加。
"""

from __future__ import annotations

import asyncio
import time


async def _slow_task() -> int:
    await asyncio.sleep(0.1)
    return 1


async def test_gather_overlaps_sleep() -> None:
    start = time.perf_counter()
    results = await asyncio.gather(*[_slow_task() for _ in range(5)])
    cost = time.perf_counter() - start

    assert results == [1, 1, 1, 1, 1]
    # 5 个各 0.1s 的任务：串行要 0.5s，并发应明显少于 0.3s
    assert cost < 0.3
