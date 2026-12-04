"""Agent run admission and cancellation."""

import asyncio

import pytest

from lab.api.agent_runs import AgentRunRegistry
from lab.core.errors import ConcurrencyLimitError


async def test_full_registry_retains_active_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.api.agent_runs.MAX_RUNS", 2)
    registry = AgentRunRegistry()
    first = registry.create(request_id="a", created=0, model="m")
    second = registry.create(request_id="b", created=1, model="m")

    with pytest.raises(ConcurrencyLimitError):
        registry.create(request_id="c", created=2, model="m")

    assert registry.get(first.run_id) is first
    registry.finish(second)
    third = registry.create(request_id="c", created=2, model="m")
    assert registry.get(first.run_id) is first
    assert registry.get(second.run_id) is None
    assert registry.get(third.run_id) is third


async def test_cancel_before_task_starts_reaches_terminal_state() -> None:
    registry = AgentRunRegistry()
    run = registry.create(request_id="a", created=0, model="m")
    task = registry.start(run, asyncio.sleep(60))

    assert registry.cancel(run)
    await asyncio.gather(task, return_exceptions=True)

    assert run.done
    assert not registry.cancel(run)
