"""对话模式（`/v1/chat/completions`）超窗自动压缩的测试。

用鸭子类型假客户端（不联网、不花钱）。假客户端必须**分成两类调用**：
摘要请求（单条 user 消息、带「记录开始」标记）与真正的对话请求 ——
压缩本身也要调一次模型，混在一起就没法断言「压缩前后各发生了什么」。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.cost import Usage
from lab.core.errors import ContextWindowExceeded
from lab.core.usage import UsageLedger
from lab.providers.base import LLMResponse, StreamUsage, UsageCallback

#: 摘要请求里那个分节标记；用来把「摘要调用」和「对话调用」区分开。
_SUMMARY_MARKER = "记录开始"


def _is_summary_request(prompt: list[dict[str, Any]]) -> bool:
    """这次 `complete` 是不是压缩器在要摘要？"""
    return len(prompt) == 1 and _SUMMARY_MARKER in str(prompt[0].get("content", ""))


def _overflow() -> ContextWindowExceeded:
    return ContextWindowExceeded("输入超过模型的上下文窗口", detail="context_length_exceeded")


def _long_history(count: int = 14) -> list[dict[str, str]]:
    """足够长的历史，保证压缩器有东西可压（默认保留最近 8 条）。"""
    messages: list[dict[str, str]] = [{"role": "user", "content": "第一句"}]
    for index in range(count):
        role = "assistant" if index % 2 == 0 else "user"
        messages.append({"role": role, "content": f"第 {index} 句"})
    return messages


class _CompactionClient:
    """非流式假客户端：前 `overflow_times` 次对话请求报超窗，之后正常。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(self, *, overflow_times: int = 1, summary: str = "早期步骤的摘要正文") -> None:
        self.overflow_times = overflow_times
        self.summary = summary
        #: 每次**对话**请求收到的历史快照（不含摘要调用）。
        self.chat_requests: list[list[dict[str, Any]]] = []
        #: 摘要调用收到过几次。
        self.summary_calls = 0

    def complete(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> LLMResponse:
        assert isinstance(prompt, list)
        if _is_summary_request(prompt):
            self.summary_calls += 1
            return LLMResponse(
                content=self.summary,
                model="deepseek-flash",
                provider="deepseek",
                usage=Usage(prompt_tokens=800, completion_tokens=120),
                cost_usd=0.000_02,
            )
        self.chat_requests.append(list(prompt))
        if len(self.chat_requests) <= self.overflow_times:
            raise _overflow()
        return LLMResponse(
            content="压缩之后的回答",
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=90, completion_tokens=8),
            cost_usd=0.000_001,
        )


class _CompactionStreamClient:
    """流式假客户端：前 `overflow_times` 次 `next()` 报超窗。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(
        self,
        *,
        overflow_times: int = 1,
        summary: str = "早期步骤的摘要正文",
        chunks: tuple[str, ...] = ("好", "的"),
    ) -> None:
        self.overflow_times = overflow_times
        self.summary = summary
        self._chunks = chunks
        self.chat_requests: list[list[dict[str, Any]]] = []
        self.summary_calls = 0

    def complete(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """压缩器走的是 `complete`，流式端点也要支持。"""
        assert isinstance(prompt, list)
        self.summary_calls += 1
        return LLMResponse(
            content=self.summary,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=800, completion_tokens=120),
            cost_usd=0.000_02,
        )

    def stream(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_usage: UsageCallback | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> Any:
        # 必须是生成器：真实客户的 `client.stream()` 也是生成器，错误在第一次
        # `next()` 时才抛 —— 端点代码正是靠这个才来得及改状态码。
        assert isinstance(prompt, list)
        self.chat_requests.append(list(prompt))
        if len(self.chat_requests) <= self.overflow_times:
            raise _overflow()
        yield from self._chunks
        if on_usage is not None:
            on_usage(
                StreamUsage(
                    usage=Usage(prompt_tokens=90, completion_tokens=2),
                    model="deepseek/deepseek-flash",
                    provider="deepseek",
                    cost_usd=0.000_001,
                )
            )


def _client_with(fake: object, ledger: UsageLedger | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: (
        ledger if ledger is not None else UsageLedger()
    )
    return TestClient(app)


def _sse_frames(client: TestClient, body: dict[str, Any]) -> list[dict[str, Any]]:
    """收集所有 `data:` 帧，跳过心跳注释行与 `[DONE]`。"""
    import json

    frames: list[dict[str, Any]] = []
    with client.stream("POST", "/v1/chat/completions", json=body) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line or not line.startswith("data: "):
                continue
            raw = line[len("data: ") :]
            if raw.strip() == "[DONE]":
                continue
            frames.append(json.loads(raw))
    return frames


# ---------- 非流式 ----------


def test_non_stream_compacts_then_retries() -> None:
    """超窗后压一次历史再发，响应里带 compaction 说明。"""
    fake = _CompactionClient()
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": _long_history(), "stream": False},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"]["content"] == "压缩之后的回答"
    assert body["compaction"] is not None
    assert body["compaction"]["summary"] == "早期步骤的摘要正文"
    assert body["compaction"]["dropped"] > 0
    assert body["compaction"]["kept"] >= 1
    # 两次对话请求：第一次原始历史，第二次压缩后的历史明显更短。
    assert len(fake.chat_requests) == 2
    assert len(fake.chat_requests[1]) < len(fake.chat_requests[0])


def test_non_stream_compaction_is_counted_in_the_ledger() -> None:
    """摘要那一次模型调用也要进账本 —— 不然 token 预算是假账。"""
    ledger = UsageLedger()
    fake = _CompactionClient()
    client = _client_with(fake, ledger)

    client.post("/v1/chat/completions", json={"messages": _long_history(), "stream": False})

    snapshot = ledger.snapshot()
    assert snapshot["requests"] == 2, "摘要调用 + 重试后的对话调用，两条都要记"
    routes = {item["route"] for item in snapshot["recent"]}
    assert routes == {"/v1/chat/completions"}


def test_non_stream_without_compaction_has_null_field() -> None:
    """没压缩时 `compaction` 是 null，前端据此判断「这里没丢东西」。"""
    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)

    resp = client.post("/v1/chat/completions", json={"messages": _long_history(2)})

    assert resp.status_code == 200
    assert resp.json()["compaction"] is None
    assert fake.summary_calls == 0, "没超窗就不该花一次摘要调用"


def test_non_stream_raises_the_original_error_when_nothing_to_compact() -> None:
    """历史太短压不动：返回 502（而不是 500，也不是假装成功）。"""
    fake = _CompactionClient()
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "就一句"}], "stream": False},
    )

    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "context_window_exceeded"
    # 0 次摘要调用：只有一条消息时「没什么可压」是**结构上**就能判定的
    # （`len(units) <= keep`），不必先花一次模型调用才发现。一行超长文本确实
    # 压不动 —— 压缩只能删轮次，删不掉一条消息内部的内容。
    assert fake.summary_calls == 0


# ---------- context_summary 注入 ----------


def test_context_summary_is_injected_as_a_user_message() -> None:
    """客户端带回来的摘要要插在 system 之后、正文之前。"""
    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={
            "messages": [
                {"role": "system", "content": "你是助手"},
                {"role": "user", "content": "继续"},
            ],
            "context_summary": "前面聊过部署脚本",
        },
    )

    assert resp.status_code == 200
    seen = fake.chat_requests[-1]
    assert [m["role"] for m in seen] == ["system", "user", "user"]
    assert seen[0]["content"] == "你是助手", "system 不能被挤到后面去"
    assert "前面聊过部署脚本" in seen[1]["content"]
    assert seen[2]["content"] == "继续"


def test_missing_context_summary_leaves_history_untouched() -> None:
    """不传 `context_summary` 时历史原样发出去 —— 老客户端的请求体没这个字段。"""
    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)

    client.post(
        "/v1/chat/completions",
        json={"messages": [_long_history(2)[0]]},
    )

    seen = fake.chat_requests[-1]
    assert [m["role"] for m in seen] == ["user"]
    assert seen[0]["content"] == "第一句"


# ---------- 流式 ----------


def test_stream_emits_context_compacted_before_text() -> None:
    """流式：压缩帧必须是第一帧，正文在它之后。"""
    fake = _CompactionStreamClient()
    client = _client_with(fake)

    frames = _sse_frames(client, {"messages": _long_history(), "stream": True})

    assert frames[0]["type"] == "context_compacted"
    assert frames[0]["reason"] == "overflow"
    assert frames[0]["summary"] == "早期步骤的摘要正文"
    assert frames[0]["dropped"] > 0
    texts = [frame["choices"][0]["delta"]["content"] for frame in frames if frame.get("choices")]
    assert "".join(texts) == "好的"


def test_stream_retries_with_the_compacted_history() -> None:
    """流式重试用的是压缩后的历史，不是原来那份。"""
    fake = _CompactionStreamClient()
    client = _client_with(fake)

    _sse_frames(client, {"messages": _long_history(), "stream": True})

    assert len(fake.chat_requests) == 2
    assert len(fake.chat_requests[1]) < len(fake.chat_requests[0])


def test_stream_without_compaction_has_no_context_frame() -> None:
    """没超窗时流里不该出现压缩帧。"""
    fake = _CompactionStreamClient(overflow_times=0)
    client = _client_with(fake)

    frames = _sse_frames(client, {"messages": _long_history(2), "stream": True})

    assert all(frame.get("type") != "context_compacted" for frame in frames)
    assert fake.summary_calls == 0


def test_stream_fails_loudly_when_nothing_to_compact() -> None:
    """流式压不动时仍然返回 502 —— 状态码还没发出去，别降级成 SSE 错误帧。"""
    fake = _CompactionStreamClient()
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "就一句"}], "stream": True},
    )

    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "context_window_exceeded"


def test_stream_compaction_is_counted_in_the_ledger() -> None:
    """流式同样要把摘要调用记进账本。"""
    ledger = UsageLedger()
    fake = _CompactionStreamClient()
    client = _client_with(fake, ledger)

    _sse_frames(client, {"messages": _long_history(), "stream": True})

    assert ledger.snapshot()["requests"] == 2


# ---------- 压缩阈值/保留条数的常量约束 ----------


def test_chat_keep_recent_is_more_than_the_agent_default() -> None:
    """对话模式必须比任务模式留得多，否则一次问答之后什么都不剩。"""
    from lab.agent.compaction import (
        DEFAULT_CHAT_KEEP_RECENT_MESSAGES,
        DEFAULT_KEEP_RECENT_STEPS,
    )

    assert DEFAULT_CHAT_KEEP_RECENT_MESSAGES > DEFAULT_KEEP_RECENT_STEPS
    assert DEFAULT_CHAT_KEEP_RECENT_MESSAGES >= 4


def test_overflow_is_mapped_to_502_not_500() -> None:
    """超窗是「输入太长」，不是「服务坏了」。"""
    from lab.api.errors import _STATUS_BY_CODE

    assert _STATUS_BY_CODE["context_window_exceeded"] == 502


@pytest.mark.parametrize("stream", [False, True])
def test_compaction_reports_the_same_summary_in_both_modes(stream: bool) -> None:
    """两种模式回传的摘要必须一模一样 —— 前端按下一次请求带回去的就是它。"""
    if stream:
        fake: Any = _CompactionStreamClient()
        client = _client_with(fake)
        frames = _sse_frames(client, {"messages": _long_history(), "stream": True})
        assert frames[0]["summary"] == fake.summary
    else:
        fake = _CompactionClient()
        client = _client_with(fake)
        resp = client.post(
            "/v1/chat/completions", json={"messages": _long_history(), "stream": False}
        )
        assert resp.json()["compaction"]["summary"] == fake.summary


# ---------- 主动压缩（按估算值 ≥256k，发请求之前就压） ----------


def _oversized_history() -> list[dict[str, str]]:
    """足够长且**估得动**的历史：把一大段正文放在最早的几条里。

    那段文字必须落在保留区之外，否则压完它还在，`dropped` 为 0 就白压了。
    300k 个汉字按估算器就是 300k token，稳稳越过 256k 门槛。
    """
    messages: list[dict[str, str]] = [{"role": "user", "content": "测" * 300_000}]
    for index in range(14):
        role = "assistant" if index % 2 == 0 else "user"
        messages.append({"role": role, "content": f"第 {index} 句"})
    return messages


def test_non_stream_compacts_proactively_before_the_request() -> None:
    """估算值越过 256k 时，发请求之前就先压一轮。

    这样上游根本不会看到超窗，用户看到的是一次正常回答 + 一条压缩说明；
    如果只留「等上游拒绝再压」那条路，每次长对话都要先吃一次 400 才转弯。
    """
    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": _oversized_history(), "stream": False},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["compaction"] is not None
    assert body["compaction"]["dropped"] > 0
    assert fake.summary_calls == 1, "主动压缩要花且只花一次摘要调用"
    assert len(fake.chat_requests) == 1, "压完直接发，不该再有第二次尝试"
    assert len(fake.chat_requests[0]) < 15, "发出去的历史必须已经是压缩后的"


def test_stream_compaction_frame_says_proactive() -> None:
    """流式主动压缩的帧要标 `reason="proactive"`，与超窗兜底区分开。

    前端靠这个字段判断「这次压缩是我预期的，还是上游已经拒绝过一次」——
    两者对用户的意义不同（后者意味着上一轮确实撞墙了）。
    """
    fake = _CompactionStreamClient(overflow_times=0)
    client = _client_with(fake)

    frames = _sse_frames(client, {"messages": _oversized_history(), "stream": True})

    assert frames[0]["type"] == "context_compacted"
    assert frames[0]["reason"] == "proactive"
    assert frames[0]["dropped"] > 0
    assert fake.summary_calls == 1
    assert len(fake.chat_requests) == 1


def test_short_history_is_below_the_threshold() -> None:
    """普通长度的历史不触发主动压缩 —— 那一轮摘要调用是真金白银。"""
    from lab.agent.compaction import DEFAULT_CHAT_CONTEXT_TOKENS, estimate_messages_tokens

    history = _long_history()
    assert estimate_messages_tokens(history) < DEFAULT_CHAT_CONTEXT_TOKENS

    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)
    resp = client.post("/v1/chat/completions", json={"messages": history, "stream": False})

    assert resp.status_code == 200
    assert resp.json()["compaction"] is None
    assert fake.summary_calls == 0


def test_oversized_but_uncompactable_history_still_goes_through() -> None:
    """超了阈值但**结构上压不动**时不要拦下请求。

    只有一条巨长的消息时压缩器无东西可压（`len(units) <= keep` 返回 None）。
    这时不能因此报错 —— 用户的这次请求可能本来就能成功（阈值是估算的，
    有 ±15% 误差，估高一点很正常）。压不动就当没这回事，让请求照发。
    """
    fake = _CompactionClient(overflow_times=0)
    client = _client_with(fake)

    resp = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "测" * 300_000}], "stream": False},
    )

    assert resp.status_code == 200
    assert resp.json()["compaction"] is None
    assert fake.summary_calls == 0, "结构上就判定了压不动，不该先花一次调用"
