"""W13：请求作用域的 ContextVar。

它存在的理由只有一个：`LLMClient.complete()` 不加参数也能知道「这是哪个请求」。
所以测试要钉住的是**不泄漏** —— 上一个请求的 id 挂到下一个请求上，比没有 id 更糟。
"""

from __future__ import annotations

import asyncio

from lab.core import request_scope


def test_no_request_id_outside_a_request() -> None:
    assert request_scope.current() is None


def test_bound_sets_and_resets() -> None:
    with request_scope.bound("req-1"):
        assert request_scope.current() == "req-1"
    assert request_scope.current() is None


def test_nested_bindings_restore_the_outer_one() -> None:
    with request_scope.bound("outer"):
        with request_scope.bound("inner"):
            assert request_scope.current() == "inner"
        assert request_scope.current() == "outer"
    assert request_scope.current() is None


def test_reset_also_happens_when_the_body_raises() -> None:
    try:
        with request_scope.bound("req-1"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert request_scope.current() is None


def test_to_thread_sees_the_context() -> None:
    """`asyncio.to_thread` 会 copy_context：余额钩子在工具调用线程里也读得到。"""

    async def main() -> str | None:
        with request_scope.bound("req-9"):
            return await asyncio.to_thread(request_scope.current)

    assert asyncio.run(main()) == "req-9"
    assert request_scope.current() is None
