"""run 事件日志的单元测试：序号、上限、回收、幂等取消。"""

from __future__ import annotations

import asyncio
import json

import pytest

from lab.api.agent_runs import (
    MAX_EVENTS,
    MAX_RUNS,
    RUN_TTL_S,
    AgentRun,
    AgentRunRegistry,
)


def _registry() -> AgentRunRegistry:
    return AgentRunRegistry()


def _run(registry: AgentRunRegistry, created: int = 1) -> AgentRun:
    return registry.create(request_id="req-1", created=created, model="mock/mock-chat")


def test_publish_numbers_frames_and_events_after_filters() -> None:
    registry = _registry()
    run = _run(registry)

    run.publish(json.dumps({"type": "step_started", "step": 1}))
    run.publish(json.dumps({"type": "text", "content": "嗯"}))

    assert run.last_seq == 2
    assert [seq for seq, _ in run.events_after(0)] == [1, 2]
    assert [seq for seq, _ in run.events_after(1)] == [2]
    assert run.events_after(2) == []


def test_log_keeps_only_the_newest_frames() -> None:
    """超条数上限丢最旧的，但序号继续往前走 —— 重连方按 `Last-Event-ID` 补帧不能被回退误导。"""
    run = AgentRun(request_id="req-1", created=1, model="m")
    for index in range(MAX_EVENTS + 5):
        run.publish(json.dumps({"type": "text", "index": index}))

    kept = run.events_after(0)

    assert len(kept) == MAX_EVENTS
    assert kept[0][0] == 6
    assert run.last_seq == MAX_EVENTS + 5


def test_a_single_oversized_frame_still_advances_the_sequence() -> None:
    """单帧就超过字节上限时整帧被丢，但 seq 仍要前进，否则重放会卡在旧序号。"""
    run = AgentRun(request_id="req-1", created=1, model="m")

    run.publish("x" * (3 * 1024 * 1024))

    assert run.events_after(0) == []
    assert run.last_seq == 1


def test_finished_runs_are_reclaimed_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    now = {"value": 1_000.0}
    monkeypatch.setattr("lab.api.agent_runs.time.monotonic", lambda: now["value"])
    registry = _registry()
    run = _run(registry)
    registry.finish(run)

    registry.purge()
    assert registry.get(run.run_id) is run

    now["value"] += RUN_TTL_S + 1
    registry.purge()
    assert registry.get(run.run_id) is None


def test_oldest_completed_run_is_evicted_when_the_table_is_full() -> None:
    registry = _registry()
    first = _run(registry, created=1)
    for created in range(2, MAX_RUNS + 1):
        _run(registry, created=created)
    assert registry.get(first.run_id) is first

    registry.finish(first)
    fresh = _run(registry, created=MAX_RUNS + 1)

    assert registry.get(first.run_id) is None
    assert registry.get(fresh.run_id) is fresh


async def test_cancel_publishes_notice_then_stops_the_task() -> None:
    registry = _registry()
    run = _run(registry)
    started = asyncio.Event()

    async def _work() -> None:
        started.set()
        await asyncio.sleep(30)

    run.task = asyncio.create_task(_work())
    await started.wait()

    assert registry.cancel(run) is True
    frames = [json.loads(payload) for _seq, payload in run.events_after(0)]
    assert frames[-1]["type"] == "run_cancelled"
    assert frames[-1]["id"] == "req-1"
    assert registry.cancel(run) is False

    await asyncio.sleep(0)
    assert run.task.cancelled() is True
