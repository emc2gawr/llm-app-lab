"""定时任务接口：建、查、删、启停。

任务由进程内的调度循环执行；任务行带租约，多 worker 下同一次也只会被一方抢到。
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from lab.api.auth import require_token
from lab.core.schedule import parse
from lab.scheduler.store import SchedulerStore, describe_task


class SchedulerTaskIn(BaseModel):
    """建任务：`rrule` 只收子集语法，写错直接 422，不静默改成别的时间。"""

    name: str = Field("", max_length=100)
    prompt: str = Field(min_length=1, max_length=8_000)
    rrule: str = Field(min_length=1, max_length=200)

    @field_validator("rrule")
    @classmethod
    def _valid_rrule(cls, value: str) -> str:
        parse(value)
        return value


class SchedulerEnabledIn(BaseModel):
    enabled: bool


def _task_out(task: dict[str, Any]) -> dict[str, Any]:
    return {**task, "enabled": bool(task["enabled"]), "schedule": describe_task(task)}


def _store(request: Request) -> SchedulerStore:
    store = getattr(request.app.state, "scheduler_store", None)
    if store is None:
        store = SchedulerStore()
        request.app.state.scheduler_store = store
    return store


def register_scheduler_routes(app: FastAPI) -> None:
    """注册 `/v1/scheduler/tasks` 下的四个操作。"""

    @app.post(
        "/v1/scheduler/tasks",
        tags=["scheduler"],
        summary="建一个定时任务",
        dependencies=[Depends(require_token)],
    )
    def create_task(payload: SchedulerTaskIn, request: Request) -> dict[str, Any]:
        task = _store(request).create(name=payload.name, prompt=payload.prompt, rrule=payload.rrule)
        return _task_out(task)

    @app.get(
        "/v1/scheduler/tasks",
        tags=["scheduler"],
        summary="列出定时任务",
        dependencies=[Depends(require_token)],
    )
    def list_tasks(request: Request) -> dict[str, list[dict[str, Any]]]:
        return {"items": [_task_out(task) for task in _store(request).tasks()]}

    @app.delete(
        "/v1/scheduler/tasks/{task_id}",
        tags=["scheduler"],
        summary="删掉一个定时任务",
        dependencies=[Depends(require_token)],
    )
    def delete_task(task_id: str, request: Request) -> dict[str, bool]:
        if not _store(request).delete(task_id):
            raise HTTPException(status_code=404, detail="没有这个定时任务。")
        return {"deleted": True}

    @app.post(
        "/v1/scheduler/tasks/{task_id}/enable",
        tags=["scheduler"],
        summary="启停一个定时任务",
        dependencies=[Depends(require_token)],
    )
    def enable_task(task_id: str, payload: SchedulerEnabledIn, request: Request) -> dict[str, Any]:
        task = _store(request).set_enabled(task_id, payload.enabled)
        if task is None:
            raise HTTPException(status_code=404, detail="没有这个定时任务。")
        return _task_out(task)
