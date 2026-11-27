"""D 段：审计日志的查询接口。

只读，没有写接口 —— 审计记录只能由业务动作产生，不能由 HTTP 请求直接写入。
给一个 `POST /admin/audit` 等于让"审计"变成一份谁都能伪造的日志，
而它存在的全部意义就是"记录是真的"。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel

from lab import audit
from lab.api.auth import require_token


class AuditEventOut(BaseModel):
    """一条审计记录。字段与 `lab.audit.AuditEvent` 一一对应。"""

    id: int | None
    at: str
    action: str
    outcome: str
    target: str
    detail: str
    request_id: str
    data: dict[str, Any]


class AuditListOut(BaseModel):
    """一页审计。

    字段名刻意叫 `count` + `has_more` 而不是 `total`：这个接口**不数全表**。
    `COUNT(*)` 在审计表长到几十万行之后会变成一次全表扫，而调用方真正要知道的
    只有"还有没有下一页"。名字里带 `total` 却返顺本页条数，是在骗读代码的人 ——
    那种骗法会让前端画出"共 50 条"然后把 3 万条历史藏掉。
    """

    events: list[AuditEventOut]
    #: 本页条数。
    count: int
    #: 还有没有更老的记录。
    has_more: bool
    #: 下一页的游标（本页最后一条的 id）。`None` 表示没有更多了。
    next_before_id: int | None


class AuditStatsOut(BaseModel):
    """按动作分组的计数 + 动作/结局的闭集。

    把闭集回传是刻意的：前端要画筛选下拉框，硬编码在 TS 里就会和
    `lab.audit.ACTIONS` 漂 —— 加一个动作时后端改了、前端忘了，
    那个动作的审计在界面上永远筛不出来。
    """

    counts: dict[str, int]
    actions: list[str]
    outcomes: list[str]


def register_audit_routes(app: FastAPI) -> None:
    """把 `/admin/audit` 挂到应用上。"""

    @app.get(
        "/admin/audit",
        response_model=AuditListOut,
        tags=["audit"],
        summary="查审计日志（最新的在前）",
        dependencies=[Depends(require_token)],
    )
    def list_audit(
        action: Annotated[str | None, Query(max_length=40, description="按动作筛")] = None,
        outcome: Annotated[str | None, Query(max_length=20, description="按结局筛")] = None,
        target: Annotated[
            str | None, Query(max_length=200, description="按目标包含的字符串筛")
        ] = None,
        limit: Annotated[int, Query(ge=1, le=audit.MAX_LIMIT, description="本页条数")] = (
            audit.DEFAULT_LIMIT
        ),
        before_id: Annotated[
            int | None, Query(ge=1, description="游标：只要 id 小于它的（翻页用）")
        ] = None,
    ) -> dict[str, Any]:
        """查审计。

        `limit` 的上限由 `audit.MAX_LIMIT` 兜（500）：审计表会一直长，
        不设上限的话一次 `limit=1000000` 就能把进程内存打满。

        多取一条来判断"还有没有下一页"，省掉一次 `COUNT(*)`：审计表是只增的，
        全表计数会随历史线性变慢，而这个接口是**打开审计页就会调**的。
        """
        events = audit.query(
            action=action,
            outcome=outcome,
            target_contains=target,
            limit=limit,
            before_id=before_id,
        )
        has_more = len(events) >= limit
        return {
            "events": [event.to_public() for event in events],
            "count": len(events),
            "has_more": has_more,
            "next_before_id": events[-1].id if events and has_more else None,
        }

    @app.get(
        "/admin/audit/stats",
        response_model=AuditStatsOut,
        tags=["audit"],
        summary="审计的分类计数与可选值",
        dependencies=[Depends(require_token)],
    )
    def audit_stats() -> dict[str, Any]:
        """各动作多少条，以及筛选框该显示什么。

        `counts` 里只出现"至少有一条记录"的动作；`actions` 才是闭集全集 ——
        前端要用后者画下拉框，前者只用来显示数字，两者用途不同。
        """
        return {
            "counts": audit.counts(),
            "actions": list(audit.ACTIONS),
            "outcomes": list(audit.OUTCOMES),
        }


__all__ = [
    "AuditEventOut",
    "AuditListOut",
    "AuditStatsOut",
    "register_audit_routes",
]
