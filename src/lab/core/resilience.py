"""韧性原语：线程安全的熔断器（`CircuitBreaker`）与本地并发闸门（`ConcurrencyLimiter`）。"""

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
    """按 key（通常是 `provider:model`）隔离的熔断器。

    failure_threshold：连续失败多少次后打开（>=1）；recovery_timeout：冷却多少秒再放探针（>0）。
    """

    def __init__(self, *, failure_threshold: int = 3, recovery_timeout: float = 30.0) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold 必须 >= 1")
        if recovery_timeout <= 0:
            raise ValueError("recovery_timeout 必须 > 0")

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout

        # FastAPI 的同步路由跑在线程池里，多个请求会并发读写，用一把锁保护全部状态（锁内只做 O(1)）。
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._states: dict[str, CircuitState] = {}
        self._opened_at: dict[str, float] = {}
        # 半开状态下只允许一个探针请求，其余继续快速失败。
        self._probe_in_flight: dict[str, object] = {}

    def state(self, key: str, *, now: float | None = None) -> CircuitState:
        """返回当前状态；OPEN 且冷却已过时返回 HALF_OPEN（只读，不占用探针）。"""
        with self._lock:
            return self._effective_state_locked(key, self._clock(now))

    def is_available(self, key: str, *, now: float | None = None) -> bool:
        """调用前询问能不能发请求：CLOSED 可以；OPEN 且未到冷却时间不可以；
        OPEN 且冷却已过转 HALF_OPEN 并只放行一个探针；HALF_OPEN 已有探针在飞时不可以。
        """
        admitted, _ = self._admit(key, now=now)
        return admitted

    @contextmanager
    def attempt(self, key: str) -> Iterator[bool]:
        """Admit an attempt and release its probe when no outcome is recorded."""
        admitted, probe = self._admit(key)
        try:
            yield admitted
        finally:
            if probe is not None:
                with self._lock:
                    if self._probe_in_flight.get(key) is probe:
                        del self._probe_in_flight[key]

    def _admit(self, key: str, *, now: float | None = None) -> tuple[bool, object | None]:
        with self._lock:
            state = self._effective_state_locked(key, self._clock(now))
            if state is CircuitState.CLOSED:
                return True, None
            if state is CircuitState.OPEN or key in self._probe_in_flight:
                return False, None

            probe = object()
            self._probe_in_flight[key] = probe
            return True, probe

    def record_success(self, key: str) -> None:
        """一次成功调用：清零失败计数，直接回到 CLOSED（探针成功也走这里）。"""
        with self._lock:
            self._failures.pop(key, None)
            self._states.pop(key, None)
            self._opened_at.pop(key, None)
            self._probe_in_flight.pop(key, None)

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        """一次失败调用：累计失败；达到阈值或探针失败时打开熔断。"""
        with self._lock:
            current = self._clock(now)
            state = self._effective_state_locked(key, current)

            if state is CircuitState.OPEN:
                # 可能是熔断前就发出的请求刚失败；保持打开，不重置 opened_at（否则失败会不断延长冷却）。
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
        self._probe_in_flight.pop(key, None)


class ConcurrencyLimiter:
    """本地并发闸门：限制同一时刻在飞的 LLM 请求数。

    用 `threading.BoundedSemaphore` 而非 asyncio 版（provider 同步阻塞，并发在 Starlette 线程池里）；超时抛 `ConcurrencyLimitError`（不属于 `ProviderError`，`FallbackChain` 不会因此切备用——本地已满，切了更糟）。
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
        """占用一个名额；`timeout=0` 不等待，默认用构造时的 acquire_timeout，避免请求无限期挂住。"""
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
        """上下文管理器版本：`with limiter.slot(): ...` 自动释放；流式提前 close 时 finally 也会释放。"""
        self.acquire(timeout=timeout)
        try:
            yield
        finally:
            self.release()
