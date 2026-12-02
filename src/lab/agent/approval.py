"""写工具的用户审批登记处（fail-closed）。
审批跨两个 HTTP 请求，所以需要进程级登记处；硬限制：uvicorn 必须单 worker，否则答复到不了等待的协程。
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from typing import Any, Final, Literal

#: 审批的四种结局。**闭集且 fail-closed**：调用方只认 `allowed-once`，其余三种
#: 一律按拒绝处理；缺失、非本人、抛异常、不合规的答复者归入 `unavailable` 而非放行。
ApprovalOutcome = Literal["allowed-once", "rejected", "cancelled", "unavailable"]

#: 默认审批等待时长（秒）：太短天天误报超时，太长会让「忘了点」的对话一直挂着。
DEFAULT_APPROVAL_TIMEOUT_S: Final[float] = 120.0

#: 没人订阅时的挂起上限（秒）：刷新期间不急着拒绝，但也不能无限等（对齐 Studio 的 park 300s）。
DEFAULT_PARK_TIMEOUT_S: Final[float] = 300.0

#: 一张审批单从登记到裁决的总天花板：各处预算叠加也不能把它挂过一小时。
MAX_WAIT_S: Final[float] = 3600.0

#: 轮询粒度：答复能立刻唤醒（`asyncio.wait`），"有没有人订阅"的变化也够快生效。
_TICK_S: Final[float] = 0.05

#: 一个进程里最多同时挂多少个待审请求。只是防御，正常用不到。
MAX_PENDING: Final[int] = 64

#: 客户端只能提交这两种；`cancelled` / `unavailable` 由服务端产生，不接受客户端指定 ——
#: 否则客户端能把「服务端内部异常」伪装成用户的选择，审计就失真了。
CLIENT_DECISIONS: Final[tuple[str, ...]] = ("allowed-once", "rejected")

#: `request_id` 里分隔 uuid 与发单进程 pid 的字符，id 形如 `<uuid4hex>-<pid>`。
#: 把 pid 编进 id，多 worker 时 B 进程才能不依赖任何跨进程状态判断「这单不是本进程发的」。
#: uuid4().hex 只含 `[0-9a-f]`，`-` 不会出现在前半段，rpartition 切分是安全的。
PID_SEP: Final[str] = "-"


def pid_of(request_id: str) -> int | None:
    """从 request_id 里取出发单进程的 pid；格式不对返回 None，别人的 pid 说明是多 worker、必须报错。"""
    head, sep, tail = request_id.rpartition(PID_SEP)
    if not sep or not head or not tail.isdigit():
        return None
    return int(tail)


class ApprovalBrokerFull(RuntimeError):
    """待审请求堆积到上限。调用方按拒绝处理，不当成 500。"""


class ApprovalBroker:
    """进程级的审批登记处：request_id -> asyncio.Future（答复从另一个请求进来，只能靠 id 找协程）。
    用 threading.Lock 而非 asyncio.Lock；run_agent 必须在 finally 里 cancel() 自己创建的 future。
    """

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_APPROVAL_TIMEOUT_S,
        park_timeout_s: float = DEFAULT_PARK_TIMEOUT_S,
        max_wait_s: float = MAX_WAIT_S,
    ) -> None:
        self._timeout_s = timeout_s
        self._park_timeout_s = park_timeout_s
        self._max_wait_s = max_wait_s
        self._lock = threading.Lock()
        self._pending: dict[str, asyncio.Future[ApprovalOutcome]] = {}
        #: `request_id -> call_id`，只用于日志与排查（前端靠 SSE 帧自己关联）。
        self._owners: dict[str, str] = {}
        #: 重建审批卡要用的元信息（工具名、参数摘要），只在单子待审期间存在。
        self._meta: dict[str, dict[str, Any]] = {}
        #: `request_id -> run_id`，查这张单子所属的 run 现在有没有订阅者。
        self._run_of: dict[str, str] = {}
        #: `run_id -> 订阅者数`；断线减、重连加。
        self._viewers: dict[str, int] = {}
        #: 出现过订阅者的 run；只有这种 run 才启用挂起语义（纯脚本场景仍按普通超时）。
        self._seen_viewers: set[str] = set()

    @property
    def timeout_s(self) -> float:
        return self._timeout_s

    def pending_count(self) -> int:
        """当前待审数量。测试与 `/healthz` 之外不要读它：它不是业务状态。"""
        with self._lock:
            return len(self._pending)

    def is_pending(self, request_id: str) -> bool:
        """这个审批单还在等答复吗。只读查询，不改变单子的生命周期。"""
        with self._lock:
            return request_id in self._pending

    def owner_of(self, request_id: str) -> str | None:
        """这个审批单对应哪个 tool call。仅诊断用。"""
        with self._lock:
            return self._owners.get(request_id)

    def pending_items(self) -> list[dict[str, Any]]:
        """重建审批卡需要的全部信息（只含还在等的单子，按登记顺序）；页面刷新后靠它复原。"""
        with self._lock:
            return [
                {"approval_id": request_id, **self._meta[request_id]}
                for request_id in self._meta
                if request_id in self._pending
            ]

    def viewer_enter(self, run_id: str) -> None:
        """有人开始订阅这条 run（SSE 连接建立）。"""
        with self._lock:
            self._viewers[run_id] = self._viewers.get(run_id, 0) + 1
            self._seen_viewers.add(run_id)

    def viewer_leave(self, run_id: str) -> None:
        """订阅结束（断开或跑完）；计数归零就删键，别让它随 run 数量一直涨。"""
        with self._lock:
            count = self._viewers.get(run_id, 0) - 1
            if count > 0:
                self._viewers[run_id] = count
            else:
                self._viewers.pop(run_id, None)

    def viewers(self, run_id: str) -> int:
        """当前订阅者数量。只读。"""
        with self._lock:
            return self._viewers.get(run_id, 0)

    def request(
        self,
        *,
        call_id: str,
        step: int = 0,
        tool_name: str = "",
        preview: str = "",
        run_id: str = "",
    ) -> tuple[str, asyncio.Future[ApprovalOutcome]]:
        """登记一次审批，返回 (request_id, future)。
        超时不在这里转成 outcome（只有调用方知道超时后该对模型说什么）；超过 MAX_PENDING 抛 ApprovalBrokerFull。
        """
        request_id = f"{uuid.uuid4().hex}{PID_SEP}{os.getpid()}"
        future: asyncio.Future[ApprovalOutcome] = asyncio.get_running_loop().create_future()
        with self._lock:
            if len(self._pending) >= MAX_PENDING:
                # 抛异常而不是返回一个「已拒绝」的 future：调用方要知道「这次根本没问出口」。
                raise ApprovalBrokerFull(
                    f"待审批请求过多（已有 {MAX_PENDING} 个），这次工具调用按拒绝处理。"
                )
            self._pending[request_id] = future
            self._owners[request_id] = call_id
            self._run_of[request_id] = run_id
            self._meta[request_id] = {
                "step": step,
                "tool_call_id": call_id,
                "tool_name": tool_name,
                "preview": preview,
            }
        return request_id, future

    def resolve(self, request_id: str, decision: ApprovalOutcome) -> bool:
        """把答复送给等待中的协程；返回 False 表示这个 id 已经不在了。
        重复提交不是错误：用户双击「允许一次」很常见，第二次必须安静失败。
        """
        with self._lock:
            future = self._pending.pop(request_id, None)
            self._owners.pop(request_id, None)
            self._meta.pop(request_id, None)
            self._run_of.pop(request_id, None)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    async def wait_decision(
        self,
        request_id: str,
        future: asyncio.Future[ApprovalOutcome],
        *,
        timeout_s: float | None = None,
    ) -> ApprovalOutcome:
        """等答复，返回结局。

        有人订阅时最长 `timeout_s`；没人订阅但这条 run 曾经有人看过时进入挂起（park，
        刷新页面就属于这种），挂起上限 `park_timeout_s`；总时长到 `max_wait_s` 兜底。
        从来没人订阅过的纯脚本场景按普通超时 —— 否则永远等不到答复。
        """
        budget = self._timeout_s if timeout_s is None else timeout_s
        with self._lock:
            run_id = self._run_of.get(request_id, "")
            parking = bool(run_id) and run_id in self._seen_viewers
        watched_s = 0.0
        parked_s = 0.0
        total_s = 0.0
        was_watched = False
        while True:
            done, _ = await asyncio.wait({future}, timeout=_TICK_S)
            if future in done:
                return "unavailable" if future.cancelled() else future.result()
            total_s += _TICK_S
            watched = bool(run_id) and self.viewers(run_id) > 0
            if not parking:
                watched_s += _TICK_S
                if watched_s >= budget:
                    return "unavailable"
            elif watched:
                if not was_watched:
                    watched_s = 0.0  # 重连回来给一轮新的等待预算
                watched_s += _TICK_S
                parked_s = 0.0
                if watched_s >= budget:
                    return "unavailable"
            else:
                parked_s += _TICK_S
                if parked_s >= self._park_timeout_s:
                    return "unavailable"
            was_watched = watched
            if total_s >= self._max_wait_s:
                return "unavailable"

    def cancel(self, request_id: str) -> bool:
        """撤回一次审批（调用方被取消或断开时用）。结局是 `cancelled`。"""
        return self.resolve(request_id, "cancelled")

    def cancel_all(self) -> int:
        """撤回全部待审请求，返回撤回了几个；只在服务关闭时用。
        必须逐条走 pop -> set_result，不能先 clear()：否则 await 中的协程永久挂起（关停超时硬杀）。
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
    "DEFAULT_PARK_TIMEOUT_S",
    "MAX_WAIT_S",
    "MAX_PENDING",
    "PID_SEP",
    "ApprovalBroker",
    "ApprovalBrokerFull",
    "ApprovalOutcome",
    "pid_of",
]
