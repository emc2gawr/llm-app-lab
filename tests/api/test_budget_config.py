"""任务模式的预算旋钮：请求体字段、上下界、透传到 `run_agent`。

为什么单独一个文件：这三个字段是**公开 API 的一部分**，写错的症状是「前端传了
但没生效」或者「忘传了却不报错」。两种都不会让任何现有测试变红 —— 前者只是行为
退回到默认预算，后者是同样的静默。所以既要测校验（越界要 422），也要测透传
（真到了 `run_agent` 的参数里）。

不用 mock 掉 `run_agent`：那会测出「我们调用了自己写的那句调用」，而真正要钉的是
`run_agent` 收到 `max_steps=2` 时**真的在第 2 步截断**。所以走真实链路，用
`MockProvider` 制造一个永远要调工具的模型 —— 它会被 `max_steps` 切掉。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.agent.compaction import DEFAULT_COMPACT_TRIGGER_TOKENS, DEFAULT_MAX_COMPACTIONS
from lab.agent.loop import (
    DEFAULT_MAX_REPEATS,
    DEFAULT_MAX_STEPS,
    DEFAULT_TOKEN_BUDGET,
)
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_reranker
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import ToolCall, Usage
from lab.providers.mock import MockProvider

#: `_FakeEmbedder` 要的维度。本文件的用例不真的走向量化，只要能构造出来就行。
_DIM = 16


class _FakeSession:
    """`get_rag_session` 的替身：这些用例不碰数据库。"""

    async def commit(self) -> None:  # pragma: no cover - 不会被调到
        return None


class _FakeEmbedder:
    """满足 `Embedder` 协议的最小实现。"""

    dim = _DIM
    model = "fake-embedding"
    provider = "api"
    api_calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover
        return [[0.0] * _DIM for _ in texts]


def _payload(**extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": "帮我写个脚本"}],
        "stream": True,
    }
    body.update(extra)
    return body


def _post(body: dict[str, Any], *, tokens_per_call: int = 8) -> Any:
    """打一次 `/v1/agent/chat`，返回解析好的 SSE 帧。

    `tokens_per_call` 是让 mock 每轮报多少 token。测 token 预算时才需要调大：
    `MockProvider` 默认只报 8 个（5 + 3），跑到 30 步也撞不上 1000 的下界 ——
    那样测出来的"预算没生效"是假的，实际是预算根本没被逼近。
    """
    # 显式给一份假配置：不要依赖开发者本机的 .env（见 tests/conftest.py）。
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    # 每一轮都要工具：max_steps 小的时候它跑不完，只能被护栏截断。
    provider = MockProvider(
        settings=settings,
        content="好的。",
        usage=Usage(prompt_tokens=tokens_per_call - 3, completion_tokens=3),
        tool_call_rounds=[
            [ToolCall(id=f"call-{i}", name="calculate", arguments='{"expression": "1+1"}')]
            for i in range(50)
        ],
    )
    client = LLMClient([Deployment(provider, "mock/mock-chat")], settings=settings)
    ledger = UsageLedger()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: client
    app.dependency_overrides[get_usage_ledger] = lambda: ledger

    async def _session() -> AsyncIterator[Any]:
        yield _FakeSession()

    async def _hybrid(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def _rerank(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("本用例不该调用重排")

    app.dependency_overrides[get_rag_session] = _session
    app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    app.dependency_overrides[get_reranker] = lambda: _rerank

    with TestClient(app) as test_client:
        response = test_client.post("/v1/agent/chat", json=body)
    assert response.status_code == 200, response.text
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ") and not line.endswith("[DONE]")
    ]


# -------------------------------------------------------------------- 唯一那套


def test_steps_are_unbounded() -> None:
    """不设步数上限 —— 这是「无限步」这个需求的落点。

    写死成任何具体数字（12、30、100）都只是把「跑到一半停」推迟几步：真正长的
    任务什么时候结束只有模型知道。上限拿掉的代价不是无限的，因为 token 预算和
    上下文压缩这两道闸门还在（见下面两条）。
    """
    assert DEFAULT_MAX_STEPS is None


def test_token_budget_is_a_runaway_brake_not_a_target() -> None:
    """100 万 token 是「跑飞了拉闸」，不是「任务该花这么多」。

    定小了（以前那个 4 万）无限步就是个说法：模型改到第五六个来回就撞上预算
    停了，症状和步数上限一模一样。定大了则失去意义 —— 模型进入死循环（反复读
    同一个大文件）时必须能停。所以留一个量级上的窗口。
    """
    assert DEFAULT_TOKEN_BUDGET >= 200_000
    assert DEFAULT_TOKEN_BUDGET < 10_000_000


def test_same_args_may_repeat_a_few_times() -> None:
    """「改完文件重跑同一条命令」的参数完全一样，不该被当成死循环拦掉。

    2 会误伤（第 3 次就 `blocked`），而完全放开则拦不住真死循环 —— 同样的输入
    连跑十次不可能有新结果。
    """
    assert DEFAULT_MAX_REPEATS >= 3
    assert DEFAULT_MAX_REPEATS <= 10


def test_compaction_is_always_on() -> None:
    """步数放开与压缩是一件事的两半，所以压缩不是一个可选开关。

    只放开步数：历史每步重发，十几步后必撑爆窗口，对话以「上游 400」结束。
    只开压缩：以前那 6 步就到顶，压缩永远不触发，纯属白改。
    """
    from lab.api.agent_routes import _resolve_budget
    from lab.api.schemas import ChatCompletionRequest, ChatMessage

    messages = [ChatMessage(role="user", content="你好")]
    budget = _resolve_budget(ChatCompletionRequest(messages=messages))

    assert budget.max_steps is None
    assert budget.token_budget == DEFAULT_TOKEN_BUDGET
    assert budget.max_repeats == DEFAULT_MAX_REPEATS
    assert budget.compact_trigger_tokens == DEFAULT_COMPACT_TRIGGER_TOKENS
    assert budget.max_compactions == DEFAULT_MAX_COMPACTIONS


def test_compaction_cap_scales_with_the_token_budget() -> None:
    """压缩次数上限要比「预算 ÷ 触发阈值」宽 —— 否则长任务死在最后一公里。

    默认配方是「不限步数 + 100 万 token 预算 + 4.8 万触发」，而每压一次
    `last_prompt_tokens` 会归零，所以一次合法任务最多触发
    `1_000_000 / 48_000 ≈ 21` 次。上限必须大于这个数，否则第 9 次压缩时
    `run_agent` 会在超窗兜底那支直接 raise，症状是「跑得好好的长任务突然 400」。
    也不能大得离谱 —— 它同时是病态循环（压完还是超）的刹车。
    """
    legal = DEFAULT_TOKEN_BUDGET // DEFAULT_COMPACT_TRIGGER_TOKENS
    assert DEFAULT_MAX_COMPACTIONS > legal, "上限比合法任务的压缩次数还小"
    assert DEFAULT_MAX_COMPACTIONS <= legal * 2, "上限宽出两倍以上，就不像刹车了"


def test_explicit_fields_override_the_defaults() -> None:
    """显式给值要能压过默认 —— 否则评测没法「只跑 2 步验护栏」。

    排查压缩逻辑时同样要用小步数复现，所以这个方向必须真的生效。
    """
    from lab.api.agent_routes import _resolve_budget
    from lab.api.schemas import ChatCompletionRequest, ChatMessage

    messages = [ChatMessage(role="user", content="你好")]

    shrunk = _resolve_budget(
        ChatCompletionRequest(messages=messages, max_steps=2, token_budget=5_000, max_compactions=2)
    )
    assert shrunk.max_steps == 2
    assert shrunk.token_budget == 5_000
    # 压 2 次就停 —— 评测复现压缩逻辑时要能钉住这个上限。
    assert shrunk.max_compactions == 2
    # 没给的项仍取默认 —— 覆盖是逐项叠加，不是整体替换。
    assert shrunk.max_repeats == DEFAULT_MAX_REPEATS


# ---------------------------------------------------------------- 请求体校验


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_steps", 0),
        ("max_steps", 101),
        ("token_budget", 999),
        ("token_budget", 2_000_001),
        ("max_repeats", 0),
        ("max_repeats", 11),
        ("max_compactions", 0),
        ("max_compactions", 65),
    ],
)
def test_out_of_range_budget_is_rejected(field: str, value: int) -> None:
    """越界必须 422 —— 否则客户端能把 max_steps 调成 10000 烧 token。"""
    # 显式给一份假配置：不要依赖开发者本机的 .env（见 tests/conftest.py）。
    Settings.model_validate({"LLM_API_KEY": "sk-test"})
    app = create_app()
    with TestClient(app) as client:
        response = client.post("/v1/agent/chat", json=_payload(**{field: value}))
    assert response.status_code == 422, response.text


def test_budget_fields_are_optional() -> None:
    """缺席时是合法的 —— 老客户端（前端未升级）不能因此 422。"""
    # 显式给一份假配置：不要依赖开发者本机的 .env（见 tests/conftest.py）。
    settings = Settings.model_validate({"LLM_API_KEY": "sk-test"})
    app = create_app()
    app.dependency_overrides[get_client] = lambda: LLMClient(
        [Deployment(MockProvider(settings=settings, content="好"), "mock/mock-chat")],
        settings=settings,
    )
    with TestClient(app) as client:
        response = client.post("/v1/agent/chat", json=_payload())
    assert response.status_code == 200


# -------------------------------------------------------------------- 透传效果


def test_small_max_steps_actually_truncates() -> None:
    """`max_steps=2` 要真的只跑 2 步。

    这条测的是**透传生效**：字段加了但 `agent_routes` 忘了传给 `run_agent` 时，
    这里是唯一会红的地方（默认 6 步会多跑几轮，工具调用帧数量对不上）。
    """
    payloads = _post(_payload(max_steps=2))
    tool_calls = [p for p in payloads if p.get("type") == "tool_call"]
    assert len(tool_calls) == 2, f"期望 2 次工具调用，实际 {len(tool_calls)}"


def test_larger_max_steps_allows_more_rounds() -> None:
    """同样的模型，`max_steps=5` 时应该跑满 5 轮 —— 对照上面那条。"""
    payloads = _post(_payload(max_steps=5))
    tool_calls = [p for p in payloads if p.get("type") == "tool_call"]
    assert len(tool_calls) == 5, f"期望 5 次工具调用，实际 {len(tool_calls)}"


def test_token_budget_can_stop_the_loop_early() -> None:
    """token 预算要能比 `max_steps` 先触发。

    注意不能只用默认的 mock 用量：它每轮只报 8 个 token，30 步也才 240，撞不上
    `token_budget` 的 1000 下界 —— 那样跑满 30 轮是**正确**行为，断言会误报。
    这里让每轮报 600，第 2 轮就超预算。
    """
    payloads = _post(_payload(max_steps=30, token_budget=1_000), tokens_per_call=600)
    tool_calls = [p for p in payloads if p.get("type") == "tool_call"]
    assert len(tool_calls) < 30, "token 预算没有生效，循环跑满了 max_steps"
    finished = [p for p in payloads if p.get("type") == "agent_finished"]
    assert finished, "没有 agent_finished 帧"
    assert finished[0]["stop_reason"] == "token_budget"


def test_finish_reason_reports_the_guard() -> None:
    """被护栏截断时要给出 `max_steps` / `token_budget` 这个明确原因。

    截断而不说明理由的症状最糟：用户以为模型「说完了」，实际是被掐掉的。
    """
    payloads = _post(_payload(max_steps=2))
    finished = [p for p in payloads if p.get("type") == "agent_finished"]
    assert finished, "没有 agent_finished 帧"
    assert finished[0]["stop_reason"] in {"max_steps", "token_budget"}
