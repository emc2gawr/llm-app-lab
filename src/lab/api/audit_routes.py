"""审计日志的只读查询；没有写接口 —— 审计记录只能由业务动作产生。"""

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
    """一页审计；叫 `count` + `has_more` 而不是 `total`：本接口不数全表。"""

    events: list[AuditEventOut]
    #: 本页条数。
    count: int
    #: 还有没有更老的记录。
    has_more: bool
    #: 下一页的游标（本页最后一条的 id）。`None` 表示没有更多了。
    next_before_id: int | None


class AuditStatsOut(BaseModel):
    """按动作分组的计数 + 动作/结局闭集（前端据此画筛选下拉框，避免与后端漂移）。"""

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
        """查审计；`limit` 上限 `audit.MAX_LIMIT`（500），多取一条判断 `has_more`，不做 `COUNT(*)`。"""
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
        """各动作计数 + 闭集；`counts` 只含至少一条的动作，`actions` 才是全集。"""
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
