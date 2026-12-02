"""W8-B3：审批登记处的单元测试。

这个文件只测 `ApprovalBroker` 本身的登记/送达/撤回语义，不碰 loop、不碰 HTTP。
真正容易写错的地方（fail-closed 判定、超时转结局、future 泄漏）在
`test_agent_approval_loop.py` 和 `tests/api/test_api_agent_approval.py` 里。

为什么把 broker 单拎出来测：它是**跨两个 HTTP 请求的共享状态**。这类东西一旦
有 bug，症状是"偶尔点了没反应""跑一天之后内存涨"——在集成测试里几乎无法稳定
复现。所以那几条不变量（重复答复安静失败、满员抛异常、撤回幂等）必须在这里
用直接调用钉死。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from lab.agent import approval as ap


def test_outcome_is_a_closed_four_value_set() -> None:
    """四种结局，一个都不多。

    `Literal` 在运行期不做校验，所以真正守住"闭集"的是**使用它的白名单判断**
    （`if outcome == "allowed-once"`）。这里只钉住字面值的集合，防止有人
    顺手加第五种结局却让所有 `if/elif` 分支里的 `else` 悄悄接住它。
    """
    assert ap.ApprovalOutcome.__args__ == (  # type: ignore[attr-defined]
        "allowed-once",
        "rejected",
        "cancelled",
        "unavailable",
    )


def test_client_can_only_submit_two_decisions() -> None:
    """客户端不能提交 `cancelled` / `unavailable`。

    这两个是**服务端**产生的结局（超时、断开、内部异常）。允许客户端提交，
    就等于允许它把"服务端内心异常"伪装成"用户的选择"，审计记录会说谎。
    """
    assert ap.CLIENT_DECISIONS == ("allowed-once", "rejected")
    assert set(ap.CLIENT_DECISIONS).isdisjoint({"cancelled", "unavailable"})


def test_default_timeout_is_two_minutes() -> None:
    assert ap.DEFAULT_APPROVAL_TIMEOUT_S == 120.0


async def test_request_registers_a_pending_future() -> None:
    broker = ap.ApprovalBroker()
    assert broker.pending_count() == 0

    request_id, future = broker.request(call_id="call-1")

    # `<32 位 uuid4 hex>-<pid>`：前半段是 uuid，后半段是发单进程的 pid。
    hex_part, _, pid_part = request_id.partition(ap.PID_SEP)
    assert len(hex_part) == 32
    assert pid_part.isdigit()
    assert not future.done()
    assert broker.pending_count() == 1
    assert broker.owner_of(request_id) == "call-1"


async def test_is_pending_tracks_the_lifecycle_without_side_effects() -> None:
    """查询端点靠它回答「还有没有一张卡等你点」。

    只读：查一次不能让单子被消费掉，也不能动 `pending_count`。
    """
    broker = ap.ApprovalBroker()
    request_id, _ = broker.request(call_id="call-1")

    assert broker.is_pending(request_id) is True
    assert broker.pending_count() == 1

    broker.resolve(request_id, "rejected")

    assert broker.is_pending(request_id) is False
    assert broker.pending_count() == 0
    other, _ = broker.request(call_id="call-2")
    assert broker.is_pending(request_id) is False
    assert broker.is_pending(other) is True


async def test_request_id_carries_the_issuing_pid() -> None:
    """id 里必须带 pid：多 worker 时收到答复的那个进程靠它判断「不是我发的」。"""
    import os

    broker = ap.ApprovalBroker()
    request_id, _ = broker.request(call_id="call-1")
    assert ap.pid_of(request_id) == os.getpid()


def test_pid_of_returns_none_for_foreign_ids() -> None:
    """不是本模块造的 id（双击、重放、手打）要能识别出来，不能误判成别人的。"""
    for value in ("deadbeef", "", "abc-def", "0123456789abcdef0123456789abcdef", "-5"):
        assert ap.pid_of(value) is None, value


def test_pid_of_reads_the_trailing_number() -> None:
    assert ap.pid_of("a" * 32 + "-1234") == 1234


async def test_each_request_gets_a_fresh_id() -> None:
    """两次登记不能撞 id。

    撞了就是"用户批准的是 A，被放行的是 B"。uuid4 撞的概率可以忽略，
    但这条断言顺带防止有人把 id 换成 `call_id`（同一个 tool call 重试时会重复）。
    """
    broker = ap.ApprovalBroker()
    first, _ = broker.request(call_id="same")
    second, _ = broker.request(call_id="same")
    assert first != second


async def test_resolve_delivers_the_decision() -> None:
    broker = ap.ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    assert broker.resolve(request_id, "allowed-once") is True

    assert await future == "allowed-once"
    assert broker.pending_count() == 0


async def test_resolve_removes_the_entry_so_it_cannot_be_reused() -> None:
    broker = ap.ApprovalBroker()
    request_id, _ = broker.request(call_id="call-1")
    broker.resolve(request_id, "allowed-once")

    # 同一个 id 再答复一次：已经不在了。
    assert broker.resolve(request_id, "rejected") is False
    assert broker.owner_of(request_id) is None


async def test_double_click_is_a_quiet_failure() -> None:
    """用户双击「允许一次」：第二次必须安静失败，不能抛异常。

    抛异常的话前端会弹一个"操作失败"的 toast，而实际上第一次点击已经生效了 ——
    用户会以为自己点错了，然后再点一次。
    """
    broker = ap.ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    assert broker.resolve(request_id, "allowed-once") is True
    assert broker.resolve(request_id, "allowed-once") is False

    assert await future == "allowed-once"


async def test_resolve_unknown_id_returns_false() -> None:
    broker = ap.ApprovalBroker()
    assert broker.resolve("no-such-id", "allowed-once") is False


async def test_cancel_is_a_resolve_with_cancelled() -> None:
    broker = ap.ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    assert broker.cancel(request_id) is True
    assert await future == "cancelled"


async def test_cancel_unknown_id_returns_false() -> None:
    broker = ap.ApprovalBroker()
    assert broker.cancel("no-such-id") is False


async def test_cancel_all_drains_everything_at_once() -> None:
    """关停路径：一次撤回全部，且每个都拿到 `cancelled`（不是被丢弃）。"""
    broker = ap.ApprovalBroker()
    ids = [broker.request(call_id=f"call-{i}") for i in range(3)]

    assert broker.cancel_all() == 3

    assert broker.pending_count() == 0
    for request_id, future in ids:
        assert await future == "cancelled"
        assert broker.owner_of(request_id) is None


async def test_cancel_all_on_an_empty_broker_returns_zero() -> None:
    broker = ap.ApprovalBroker()
    assert broker.cancel_all() == 0


async def test_broker_rejects_the_65th_pending_request() -> None:
    """满员时抛 `ApprovalBrokerFull`，而不是返回一个已拒绝的 future。

    差别在**调用方能不能给出不同的错误文案**：「这次根本没问出口」和
    「用户拒绝了」对模型是两种完全不同的反馈，混在一起模型会去道歉。
    """
    broker = ap.ApprovalBroker()
    for i in range(ap.MAX_PENDING):
        broker.request(call_id=f"call-{i}")

    with pytest.raises(ap.ApprovalBrokerFull) as excinfo:
        broker.request(call_id="one-too-many")

    assert str(ap.MAX_PENDING) in str(excinfo.value)
    assert broker.pending_count() == ap.MAX_PENDING


async def test_a_full_broker_recovers_after_one_is_resolved() -> None:
    """满员不是永久状态：解决掉一个就能再登记。"""
    broker = ap.ApprovalBroker()
    ids = [broker.request(call_id=f"call-{i}") for i in range(ap.MAX_PENDING)]
    broker.resolve(ids[0][0], "rejected")

    request_id, _ = broker.request(call_id="now-there-is-room")
    assert broker.pending_count() == ap.MAX_PENDING
    assert broker.owner_of(request_id) == "now-there-is-room"


async def test_timeout_is_configurable_and_reported() -> None:
    broker = ap.ApprovalBroker(timeout_s=1.5)
    assert broker.timeout_s == 1.5


async def test_two_brokers_share_nothing() -> None:
    """`app.state` 而不是模块级单例的理由：测试要能造互不干扰的两份。"""
    first = ap.ApprovalBroker()
    second = ap.ApprovalBroker()

    request_id, _ = first.request(call_id="only-in-first")

    assert first.pending_count() == 1
    assert second.pending_count() == 0
    assert second.resolve(request_id, "allowed-once") is False


@pytest.mark.parametrize("decision", ["allowed-once", "rejected", "cancelled", "unavailable"])
async def test_every_outcome_can_be_delivered(decision: str) -> None:
    """四种结局都能通过 future 送达（服务端需要能送达后三种）。"""
    broker = ap.ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")

    broker.resolve(request_id, decision)  # type: ignore[arg-type]

    assert await future == decision


async def test_cancelled_future_does_not_leak_into_the_next_request() -> None:
    """撤回一条不影响另一条 —— 这是 `cancel_all()` 不能用在请求级清理的反证。"""
    broker = ap.ApprovalBroker()
    first_id, first = broker.request(call_id="first")
    second_id, second = broker.request(call_id="second")

    broker.cancel(first_id)

    assert await first == "cancelled"
    assert not second.done()
    assert broker.resolve(second_id, "allowed-once") is True
    assert await second == "allowed-once"


async def test_resolving_a_future_the_caller_already_cancelled_is_safe() -> None:
    """调用方自己 `future.cancel()` 之后再 resolve：要安静返回 False。

    真实路径里 `_wait_for_approval` 的 finally 会 `broker.cancel()`，而
    `asyncio.wait_for` 超时也会让 future 变成 cancelled —— 两条路径可能
    先后到达同一个 id，谁都可能现在是"已结束"状态。
    """
    broker = ap.ApprovalBroker()
    request_id, future = broker.request(call_id="call-1")
    future.cancel()

    # 条目还在（cancel() 走的是 broker 的撤回，这里是直接 cancel future）
    assert broker.resolve(request_id, "allowed-once") is False
    assert broker.pending_count() == 0


def test_broker_lock_is_a_threading_lock() -> None:
    """锁的类型是刻意的：登记/取出没有 await 点，用 asyncio.Lock 会逼调用方都在协程里。"""
    import threading

    broker = ap.ApprovalBroker()
    assert isinstance(broker._lock, type(threading.Lock()))


def test_no_allow_all_policy_exists() -> None:
    """**没有 allow-all 政策**，故意的：那个开关最后一定会被长期打开。"""
    assert not hasattr(ap, "ApprovallPolicy")
    assert not hasattr(ap, "ApprovalPolicy")


async def test_concurrent_requests_do_not_interfere() -> None:
    """并发登记/答复不能串号。"""
    broker = ap.ApprovalBroker()

    async def one(index: int) -> str:
        request_id, future = broker.request(call_id=f"call-{index}")
        await asyncio.sleep(0)
        broker.resolve(request_id, "allowed-once" if index % 2 == 0 else "rejected")
        return await future

    results = await asyncio.gather(*(one(i) for i in range(10)))

    assert results == ["allowed-once" if i % 2 == 0 else "rejected" for i in range(10)]
    assert broker.pending_count() == 0


async def test_pending_items_carry_what_the_card_needs() -> None:
    """列表端点只靠登记处就能重建卡片：工具名、参数摘要、对应哪次调用都得记住。"""
    broker = ap.ApprovalBroker()
    request_id, _future = broker.request(
        call_id="call-9", step=1, tool_name="edit_file", preview='{"path": "b.py"}'
    )

    assert broker.pending_items() == [
        {
            "approval_id": request_id,
            "step": 1,
            "tool_call_id": "call-9",
            "tool_name": "edit_file",
            "preview": '{"path": "b.py"}',
        }
    ]

    broker.resolve(request_id, "allowed-once")

    assert broker.pending_items() == []


async def test_a_run_without_viewers_parks_instead_of_timing_out() -> None:
    """刷新页面后（没人订阅）审批进入挂起：不按有人看时的短超时杀单，只有 park 上限才拒。"""
    broker = ap.ApprovalBroker(park_timeout_s=0.25, max_wait_s=5.0)
    broker.viewer_enter("run-1")
    broker.viewer_leave("run-1")  # 曾经有人看，现在没有（= 用户刷新）
    request_id, future = broker.request(call_id="call-1", run_id="run-1")

    started = time.monotonic()
    outcome = await broker.wait_decision(request_id, future, timeout_s=0.05)
    elapsed = time.monotonic() - started

    assert outcome == "unavailable"
    # 0.05s 的「有人看」预算不能生效，否则刷新一次就把单子杀了
    assert elapsed >= 0.2


async def test_a_live_viewer_uses_the_short_timeout_not_park() -> None:
    """有人盯着看时仍按短超时：不能因为 park 能力就把等太久改成无限等。"""
    broker = ap.ApprovalBroker(park_timeout_s=5.0, max_wait_s=10.0)
    broker.viewer_enter("run-1")
    request_id, future = broker.request(call_id="call-1", run_id="run-1")

    started = time.monotonic()
    outcome = await broker.wait_decision(request_id, future, timeout_s=0.05)

    assert outcome == "unavailable"
    assert time.monotonic() - started < 1.0


async def test_park_semantics_only_apply_after_a_viewer_was_seen() -> None:
    """从来没有订阅者的场景（纯脚本/单测）按普通超时，否则永远等不到答复。"""
    broker = ap.ApprovalBroker(park_timeout_s=5.0, max_wait_s=10.0)
    request_id, future = broker.request(call_id="call-1", run_id="run-1")

    outcome = await broker.wait_decision(request_id, future, timeout_s=0.05)

    assert outcome == "unavailable"


async def test_viewer_count_round_trips() -> None:
    """订阅计数要成对增减；归零后不能留下空键。"""
    broker = ap.ApprovalBroker()
    broker.viewer_enter("run-1")
    broker.viewer_enter("run-1")
    assert broker.viewers("run-1") == 2
    broker.viewer_leave("run-1")
    broker.viewer_leave("run-1")
    assert broker.viewers("run-1") == 0
