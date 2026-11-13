"""W8-B3：写工具的用户审批（fail-closed 的登记处）。

## 为什么审批要独立成一个模块

审批这件事在时间上跨**两个 HTTP 请求**：SSE 流（请求 A）在 `await` 用户答复，
而答复从另一条连接（请求 B，`POST /v1/agent/approvals/{id}`）进来。两边都要
拿到同一个「等待中的答复槽」，所以需要一个进程级登记处，而不是一层回调。

两个请求是**同一个事件循环里的两个协程**，所以 `asyncio.Future` 能直接
`set_result` 跨请求送达。

这条也是它唯一的硬限制：**uvicorn 必须单 worker**。多 worker 时 A 和 B 可能
落在不同进程，`Future` 根本不在一个地址空间。本地单用户应用本来也不需要
多 worker，但把这条限制写进 `docs` 和 `lab serve` 的注释，而不是让它成为
一个「在别人机器上才复现」的 bug。
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Final, Literal

#: 审批的四种结局。**闭集且 fail-closed**：调用方只认 `allowed-once`，
#: 其余三种全部按拒绝处理。照 DSH `refs/approval.md:21-29`：
#: `callers deny on rejected, cancelled, and unavailable. A missing, non-owning,
#: throwing, or non-conforming answerer becomes unavailable rather than opening
#: the gate.`
ApprovalOutcome = Literal["allowed-once", "rejected", "cancelled", "unavailable"]

#: 默认审批等待时长。太短会天天误报超时，太长会让一次「忘了点」的对话
#: 挂到用户自己关页面。
DEFAULT_APPROVAL_TIMEOUT_S: Final[float] = 120.0

#: 一个进程里最多同时挂多少个待审请求。模型一次可以并行发多个工具调用，
#: 挂到几十个说明出问题了；上限只是防御，正常用不到。
MAX_PENDING: Final[int] = 64

#: 用户能主动提交的两种结局。`cancelled` / `unavailable` 由我们产生，不接受客户端指定 ——
#: 否则客户端可以把「服务端内心异常」伪装成用户的选择，审计就失真了。
CLIENT_DECISIONS: Final[tuple[str, ...]] = ("allowed-once", "rejected")


class ApprovalBrokerFull(RuntimeError):
    """待审请求堆积到上限。调用方按拒绝处理，不当成 500。"""


class ApprovalBroker:
    """进程级的审批登记处：`request_id -> asyncio.Future`。

    ## 为什么是全局一个 broker、而不是每个请求一个

    答复从另一个请求进来，它只知道自己手里的 `request_id`。要让它找到
    「那个正在等的协程」，登记表必须能被所有请求看到。`request_id` 是
    uuid4，不会撞；每个请求只碰自己创建的那些 id，所以不冲突。

    ## 为什么用 threading.Lock 而不是 asyncio.Lock

    登记/取出是**纯内存字典操作**，没有 `await` 点。用 `asyncio.Lock` 反而
    要求调用方必须在协程里，且和 `UsageLedger`（`src/lab/core/usage.py:69`）
    的写法不一致。真正的等待发生在 `Future` 上，那才是 asyncio 的地盘。

    ## 泄漏防护

    `asyncio.Future` 不会自己消失。前端断开、服务端异常、模型被取消这三条
    路径都会留下「永远不 resolve 的 future」，而字典只增不减 —— 进程跑到
    第二天，内存里全是死条目，且 `pending_count` 再也不归零。

    所以 `run_agent` 必须在 `finally` 里撤掉自己创建的那些（`cancel()`），
    SSE 层也必须在收尾时兜一道。**这是本模块最容易漏的一条**：漏了之后
    功能看起来完全正常，只有长时间运行才会暴露。
    """

    def __init__(self, *, timeout_s: float = DEFAULT_APPROVAL_TIMEOUT_S) -> None:
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._pending: dict[str, asyncio.Future[ApprovalOutcome]] = {}
        #: `request_id -> call_id`，只用于日志与排查（前端靠 SSE 帧自己关联）。
        self._owners: dict[str, str] = {}

    @property
    def timeout_s(self) -> float:
        return self._timeout_s

    def pending_count(self) -> int:
        """当前待审数量。测试与 `/healthz` 之外不要读它：它不是业务状态。"""
        with self._lock:
            return len(self._pending)

    def owner_of(self, request_id: str) -> str | None:
        """这个审批单对应哪个 tool call。仅诊断用。"""
        with self._lock:
            return self._owners.get(request_id)

    def request(self, *, call_id: str) -> tuple[str, asyncio.Future[ApprovalOutcome]]:
        """登记一次审批，返回 `(request_id, future)`。

        超时**不在这里转成 outcome**：只有调用方知道超时之后该给模型说什么话
        （「操作未执行」和「用户拒绝了」对模型是两种不同的反馈）。
        """
        request_id = uuid.uuid4().hex
        future: asyncio.Future[ApprovalOutcome] = asyncio.get_running_loop().create_future()
        with self._lock:
            if len(self._pending) >= MAX_PENDING:
                # 抛异常而不是返回一个「已拒绝」的 future：调用方要知道
                # 「这次根本没问出口」，才能给出不同的错误文案。
                raise ApprovalBrokerFull(
                    f"待审批请求过多（已有 {MAX_PENDING} 个），这次工具调用按拒绝处理。"
                )
            self._pending[request_id] = future
            self._owners[request_id] = call_id
        return request_id, future

    def resolve(self, request_id: str, decision: ApprovalOutcome) -> bool:
        """把答复送给等待中的协程。返回 `False` 表示这个 id 已经不在了。

        重复提交不是错误：用户双击「允许一次」是常见操作，第二次必须安静失败。
        报错只会让用户困惑「我明明点了」。
        """
        with self._lock:
            future = self._pending.pop(request_id, None)
            self._owners.pop(request_id, None)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    def cancel(self, request_id: str) -> bool:
        """撤回一次审批（调用方被取消或断开时用）。结局是 `cancelled`。"""
        return self.resolve(request_id, "cancelled")

    def cancel_all(self) -> int:
        """撤回**全部**待审请求，返回撤回了几个。

        只在服务关闭时用。请求级别的清理必须用 `cancel(request_id)`：
        用这个会把另一个并发请求正在等的审批一起拒掉。

        **不能先 `self._pending.clear()`**：那样 `resolve()` 里的
        `_pending.pop()` 会拿到 `None`，于是 quietly 返回 `False` 而
        **future 永远不会被 set_result** —— 正在 `await` 的协程就永久挂起。
        症状是关停时 uvicorn 等到超时硬杀、日志里一堆
        "task was destroyed but it is pending"，而且只在"关停时恰好有人在等
        审批"这个罕见时序下才出现。让每条都走同一条 `pop -> set_result` 路径，
        撤销逻辑就只存在一份。
        """
        with self._lock:
            pending = list(self._pending)
        cancelled = 0
        for request_id in pending:
            if self.resolve(request_id, "cancelled"):
                cancelled += 1
        return cancelled


__all__ = [
    "CLIENT_DECISIONS",
    "DEFAULT_APPROVAL_TIMEOUT_S",
    "MAX_PENDING",
    "ApprovalBroker",
    "ApprovalBrokerFull",
    "ApprovalOutcome",
]
