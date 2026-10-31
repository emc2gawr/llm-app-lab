"""W3-D1：韧性原语 —— 熔断器（Circuit Breaker）。

为什么需要它？
- 重试解决「偶发失败」；熔断解决「持续失败」。
- 当下游连续失败时，继续重试只会把线程/连接和请求预算浪费在必然失败的调用上。
- 熔断器在连续 N 次失败后「短路」一段时间：这期间直接拒绝调用，让它快速失败；
  冷却结束后只放一个「探针」请求过去，成功就恢复，失败就继续短路。

与 W1 `CooldownRegistry` 的关系：
- 旧实现只有「失败 N 次 → 冷却 M 秒」，没有半开探针，也没有并发保护。
- 本模块是更完整的实现；W3 后续会让 `FallbackChain` 改用它，旧类只保留兼容。

状态机（面试可画）：
    CLOSED --连续失败达到阈值--> OPEN
    OPEN --冷却时间到--> HALF_OPEN（只允许一个探针）
    HALF_OPEN --探针成功--> CLOSED
    HALF_OPEN --探针失败--> OPEN
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum

from lab.core.errors import ConcurrencyLimitError


class CircuitState(StrEnum):
    """熔断器的三种状态（str 混入，方便日志/JSON 直接输出）。"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """按 key（通常是 `provider:model`）隔离的线程安全熔断器。

    参数：
    - failure_threshold：连续失败多少次后打开熔断（>=1）
    - recovery_timeout：打开后冷却多少秒，再放一个探针（>0）
    """

    def __init__(self, *, failure_threshold: int = 3, recovery_timeout: float = 30.0) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold 必须 >= 1")
        if recovery_timeout <= 0:
            raise ValueError("recovery_timeout 必须 > 0")

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout

        # FastAPI 的同步路由会在线程池里跑，多个请求可能同时读写这些字典，
        # 所以用一把锁保护全部状态；锁内只做 O(1) 操作，不会成为瓶颈。
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._states: dict[str, CircuitState] = {}
        self._opened_at: dict[str, float] = {}
        # 半开状态下，只允许一个探针请求；其余请求继续快速失败。
        self._probe_in_flight: set[str] = set()

    # ------------------------------------------------------------------ 查询
    def state(self, key: str, *, now: float | None = None) -> CircuitState:
        """返回当前状态；OPEN 且冷却已过时返回 HALF_OPEN（只读，不占用探针）。"""
        with self._lock:
            return self._effective_state_locked(key, self._clock(now))

    def is_available(self, key: str, *, now: float | None = None) -> bool:
        """调用前询问：这个 key 现在能不能发请求？

        - CLOSED：可以
        - OPEN 且未到冷却时间：不可以
        - OPEN 且冷却已过：切换到 HALF_OPEN，并只放行一个探针
        - HALF_OPEN：已有探针在飞时，其他请求不可以
        """
        with self._lock:
            current = self._clock(now)
            state = self._effective_state_locked(key, current)

            if state is CircuitState.CLOSED:
                return True
            if state is CircuitState.OPEN:
                return False

            # HALF_OPEN：同一时刻只允许一个探针，避免恢复瞬间被流量打爆。
            if key in self._probe_in_flight:
                return False
            self._probe_in_flight.add(key)
            return True

    # ------------------------------------------------------------------ 记录
    def record_success(self, key: str) -> None:
        """一次成功调用：清零失败计数，直接回到 CLOSED（探针成功也走这里）。"""
        with self._lock:
            self._failures.pop(key, None)
            self._states.pop(key, None)
            self._opened_at.pop(key, None)
            self._probe_in_flight.discard(key)

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        """一次失败调用：累计失败；达到阈值或探针失败时打开熔断。"""
        with self._lock:
            current = self._clock(now)
            state = self._effective_state_locked(key, current)

            if state is CircuitState.OPEN:
                # 可能是一个在熔断前就发出的请求刚刚失败；保持打开即可，
                # 不重置 opened_at，避免失败请求不断延长冷却时间。
                return

            if state is CircuitState.HALF_OPEN:
                # 探针失败：重新打开一个完整的冷却窗口。
                self._open_locked(key, current)
                return

            failures = self._failures.get(key, 0) + 1
            if failures >= self.failure_threshold:
                self._open_locked(key, current)
            else:
                self._failures[key] = failures

    def snapshot(self, *, now: float | None = None) -> dict[str, str]:
        """返回所有已知 key 的状态，给日志/指标/调试用。"""
        with self._lock:
            current = self._clock(now)
            keys = set(self._states) | set(self._failures) | set(self._opened_at)
            return {key: self._effective_state_locked(key, current).value for key in sorted(keys)}

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _clock(now: float | None) -> float:
        return time.monotonic() if now is None else now

    def _effective_state_locked(self, key: str, now: float) -> CircuitState:
        """调用方必须持有 self._lock。"""
        state = self._states.get(key, CircuitState.CLOSED)
        if state is not CircuitState.OPEN:
            return state

        opened_at = self._opened_at.get(key)
        if opened_at is not None and now - opened_at >= self.recovery_timeout:
            # 冷却结束：进入半开，等待一个探针。
            self._states[key] = CircuitState.HALF_OPEN
            return CircuitState.HALF_OPEN
        return CircuitState.OPEN

    def _open_locked(self, key: str, now: float) -> None:
        """调用方必须持有 self._lock。"""
        self._states[key] = CircuitState.OPEN
        self._opened_at[key] = now
        self._failures[key] = 0
        self._probe_in_flight.discard(key)


class ConcurrencyLimiter:
    """本地并发闸门：限制同一时刻在飞的 LLM 请求数。

    为什么需要：
    - FastAPI 的同步路由跑在线程池里，上游慢时线程会被占满；
    - 上游通常也有 RPM/TPM 限制，无上限并发只会把 429 放大；
    - 这是「保护自己」而不是「限制用户」：排队超时就快速 503。

    实现用的是 `threading.BoundedSemaphore`，而不是 asyncio.Semaphore：
    当前 provider 的 `complete()` / `complete_stream()` 都是同步阻塞调用，
    真正的并发发生在 Starlette 的线程池里，用线程信号量才能跨线程计数。

    注意：acquire 失败抛 `ConcurrencyLimitError`，它不属于 `ProviderError`，
    所以 FallbackChain 不会把它当成「上游故障」去切备用 provider——切换也没用，
    本地已经满了，继续打上游只会更糟。
    """

    def __init__(self, max_concurrency: int = 8, *, acquire_timeout: float = 5.0) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须 >= 1")
        if acquire_timeout < 0:
            raise ValueError("acquire_timeout 必须 >= 0")

        self.max_concurrency = max_concurrency
        self.acquire_timeout = acquire_timeout
        self._semaphore = threading.BoundedSemaphore(max_concurrency)
        self._lock = threading.Lock()
        self._in_flight = 0

    @property
    def in_flight(self) -> int:
        """当前占用中的名额数（只用于日志/测试，不参与限流判断）。"""
        with self._lock:
            return self._in_flight

    def acquire(self, *, timeout: float | None = None) -> None:
        """占用一个名额；`timeout=0` 表示不等待，正数表示最多等多少秒。

        默认使用构造时的 `acquire_timeout`，避免请求无限期挂住。
        """
        wait = self.acquire_timeout if timeout is None else timeout
        if wait < 0:
            raise ValueError("timeout 必须 >= 0")

        if not self._semaphore.acquire(timeout=wait):
            raise ConcurrencyLimitError(
                "本地并发已满",
                detail=f"max_concurrency={self.max_concurrency}, waited={wait}s",
            )

        with self._lock:
            self._in_flight += 1

    def release(self) -> None:
        """归还名额。必须和 acquire 成对出现；重复 release 会抛 ValueError。"""
        with self._lock:
            if self._in_flight <= 0:
                raise RuntimeError("release 调用次数多于 acquire")
            self._in_flight -= 1
        self._semaphore.release()

    @contextmanager
    def slot(self, *, timeout: float | None = None) -> Iterator[None]:
        """上下文管理器版本：`with limiter.slot(): ...` 自动释放。

        流式场景尤其重要：调用方提前 close 生成器时，finally 里也会执行 release，
        不会因为客户端断开而泄漏名额。
        """
        self.acquire(timeout=timeout)
        try:
            yield
        finally:
            self.release()
