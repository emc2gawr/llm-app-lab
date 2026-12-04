"""W12 三期：Anthropic Messages 协议适配器的测试（全用假 HTTP，不联网）。

钉住的是**两种协议的形状差异**，不是 Anthropic SDK 的行为：

1. 请求：`system` 提到顶层、`tools` 改 `input_schema`、`max_tokens` 必填、
   `temperature` 夹到 0–1、`base_url` 带不带 `/v1` 都能拼对；
2. 消息：`role="tool"` → user 消息里的 `tool_result` 块、`assistant.tool_calls`
   → `tool_use` 块、连续同角色合并（Anthropic 要求严格交替）；
3. 响应：`content` 块数组 → 文本 + `ToolCall`、`stop_reason` 映射、用量里
   缓存 token 要和输入量相加；
4. 流式：文本在 `content_block_delta.delta.text`、用量分两帧到要拼装。

还有一个「不能退」的行为：`response_format` 在 Anthropic 上没有对应字段，
退化成 system 里一句 JSON 指令 —— 退化了要显式说明，不能假装支持。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from lab.core.errors import ProviderServerError
from lab.providers.anthropic import DEFAULT_MAX_TOKENS, AnthropicProvider
from lab.providers.base import LLMRequest, StreamUsage
from lab.providers.store import ProviderConfig


def _config(
    *, base_url: str = "https://api.anthropic.com", api_key: str = "sk-ant-test"
) -> ProviderConfig:
    return ProviderConfig(
        id="acme",
        label="Acme Claude",
        base_url=base_url,
        protocol="anthropic-messages",
        api_key=api_key,
        models=["claude-sonnet-4-5"],
        created_at=0,
    )


def _provider(**kwargs: Any) -> AnthropicProvider:
    return AnthropicProvider(_config(**kwargs))


def _req(**overrides: Any) -> LLMRequest:
    payload: dict[str, Any] = {
        "messages": [{"role": "user", "content": "hi"}],
        "model": "acme/claude-sonnet-4-5",
    }
    payload.update(overrides)
    return LLMRequest(**payload)


# ---------------------------------------------------------------- 请求侧


def test_build_request_uses_messages_endpoint_and_protocol_headers() -> None:
    """URL 是 `/v1/messages`，鉴权用 `x-api-key` + 版本头（不是 Bearer）。"""
    url, headers, body = _provider().build_request(_req())

    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "sk-ant-test"
    assert headers["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in headers
    assert body["model"] == "claude-sonnet-4-5"


def test_base_url_with_v1_suffix_is_not_doubled() -> None:
    """用户照 OpenAI 那边的直觉填 `.../v1`，不能拼成 `/v1/v1/messages`。"""
    provider = _provider(base_url="https://gw.example/v1")

    assert provider.messages_url() == "https://gw.example/v1/messages"


def test_max_tokens_is_required_so_a_default_is_sent() -> None:
    """Anthropic 的 `max_tokens` 必填；调用方没传时补默认值而不是漏字段。"""
    _, _, body = _provider().build_request(_req())

    assert body["max_tokens"] == DEFAULT_MAX_TOKENS


def test_max_tokens_from_the_request_wins() -> None:
    _, _, body = _provider().build_request(_req(max_tokens=256))

    assert body["max_tokens"] == 256


def test_temperature_is_clamped_to_anthropic_range() -> None:
    """统一请求允许到 2.0（OpenAI 上限），Anthropic 只吃 0–1。"""
    _, _, high = _provider().build_request(_req(temperature=1.7))
    _, _, low = _provider().build_request(_req(temperature=-1.0))

    assert high["temperature"] == 1.0
    assert low["temperature"] == 0.0


def test_system_messages_are_hoisted_out_of_the_conversation() -> None:
    """`system` 是顶层字段；留在 messages 里上游直接 400。"""
    messages = [
        {"role": "system", "content": "你是助手"},
        {"role": "system", "content": "回答要短"},
        {"role": "user", "content": "hi"},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["system"] == "你是助手\n\n回答要短"
    assert [m["role"] for m in body["messages"]] == ["user"]


def test_json_mode_becomes_a_system_instruction() -> None:
    """Anthropic 没有 `response_format`：退化成一句指令，且明确写清是尽力而为。"""
    _, _, body = _provider().build_request(_req(response_format={"type": "json_object"}))

    assert "JSON" in body["system"]
    assert "response_format" not in body


def test_json_schema_mode_includes_the_schema() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    _, _, body = _provider().build_request(
        _req(response_format={"type": "json_schema", "json_schema": {"schema": schema}})
    )

    assert "JSON Schema" in body["system"]
    assert '"name"' in body["system"]


def test_tools_are_converted_to_input_schema() -> None:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "calculate",
                "description": "算数",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    _, _, body = _provider().build_request(_req(tools=tools))

    assert body["tools"] == [
        {
            "name": "calculate",
            "description": "算数",
            "input_schema": {"type": "object", "properties": {}},
        }
    ]


def test_tool_without_parameters_still_gets_an_empty_schema() -> None:
    """无参工具也要有 `input_schema`，缺了上游 400。"""
    tools = [{"type": "function", "function": {"name": "now"}}]

    _, _, body = _provider().build_request(_req(tools=tools))

    assert body["tools"][0]["input_schema"] == {"type": "object", "properties": {}}
    assert "description" not in body["tools"][0]


def test_tool_round_trip_becomes_content_blocks() -> None:
    """助手工具调用 → `tool_use` 块；工具结果 → 下一条 user 的 `tool_result` 块。"""
    messages = [
        {"role": "user", "content": "1+1 等于几"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {"name": "calculate", "arguments": '{"expression": "1+1"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "2"},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][1] == {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "calculate",
                "input": {"expression": "1+1"},
            }
        ],
    }
    assert body["messages"][2] == {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "2"}],
    }


def test_consecutive_tool_results_are_merged_into_one_user_message() -> None:
    """一次返回多个工具调用时，结果必须并进同一条 user 消息。"""
    messages = [
        {"role": "user", "content": "两件事"},
        {
            "role": "assistant",
            "content": "好",
            "tool_calls": [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "one", "arguments": "{}"},
                },
                {
                    "id": "b",
                    "type": "function",
                    "function": {"name": "two", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "a", "content": "1"},
        {"role": "tool", "tool_call_id": "b", "content": "2"},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    tool_results = [
        block
        for message in body["messages"]
        for block in message["content"]
        if block["type"] == "tool_result"
    ]
    assert [block["tool_use_id"] for block in tool_results] == ["a", "b"]
    assert body["messages"][-1]["role"] == "user"
    assert body["messages"][-1]["content"] == tool_results


def test_consecutive_same_role_messages_are_merged() -> None:
    """Anthropic 要求严格交替；历史里出现连续 user 时合并块而不是丢消息。"""
    messages = [
        {"role": "user", "content": "第一句"},
        {"role": "user", "content": "第二句"},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert len(body["messages"]) == 1
    assert [block["text"] for block in body["messages"][0]["content"]] == ["第一句", "第二句"]


def test_empty_content_messages_are_dropped() -> None:
    """空文本块会被上游拒绝（"text blocks must be non-empty"），干脆不产出。"""
    messages = [
        {"role": "user", "content": ""},
        {"role": "user", "content": "真的问题"},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert len(body["messages"]) == 1
    assert body["messages"][0]["content"][0]["text"] == "真的问题"


def test_broken_tool_arguments_fall_back_to_empty_object() -> None:
    """坏 JSON 由工具层 repair，这里只保证请求发得出去（`input` 必须是对象）。"""
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "x", "type": "function", "function": {"name": "f", "arguments": "{oops"}}
            ],
        }
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][0]["content"][0]["input"] == {}


# ---------------------------------------------------------------- 响应侧


def test_parse_response_collects_text_and_tool_use() -> None:
    data = {
        "model": "claude-sonnet-4-5",
        "content": [
            {"type": "text", "text": "我来算一下"},
            {"type": "tool_use", "id": "toolu_9", "name": "calculate", "input": {"a": 1}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 7},
    }

    response = _provider().parse_response(data, _req())

    assert response.content == "我来算一下"
    assert response.finish_reason == "tool_calls"
    assert response.provider == "acme"
    assert response.tool_calls is not None
    assert response.tool_calls[0].id == "toolu_9"
    assert response.tool_calls[0].name == "calculate"
    assert response.tool_calls[0].arguments == '{"a": 1}'


def test_parse_response_maps_end_turn_to_stop() -> None:
    data = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {}}

    assert _provider().parse_response(data, _req()).finish_reason == "stop"


def test_parse_response_keeps_unknown_stop_reason_verbatim() -> None:
    """没见过的停止原因原样透传：折叠成 stop 会让「被截断」看起来像「说完了」。"""
    data = {"content": [], "stop_reason": "pause_turn", "usage": {}}

    assert _provider().parse_response(data, _req()).finish_reason == "pause_turn"


def test_parse_response_sums_cache_tokens_into_prompt() -> None:
    """Anthropic 的 input_tokens 不含缓存；prompt 总量 = 输入 + 读缓存 + 写缓存。"""
    data = {
        "content": [{"type": "text", "text": "ok"}],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_read_input_tokens": 30,
            "cache_creation_input_tokens": 4,
        },
    }

    usage = _provider().parse_response(data, _req()).usage

    assert usage.prompt_tokens == 44
    assert usage.completion_tokens == 5
    assert usage.cached_tokens == 30


def test_parse_response_without_content_is_a_degradable_error() -> None:
    """畸形响应要抛可降级的错误（能触发 fallback），而不是 KeyError → 500。"""
    with pytest.raises(ProviderServerError):
        _provider().parse_response({"error": "boom"}, _req())


# ---------------------------------------------------------------- 流式


def test_stream_text_delta_is_extracted() -> None:
    delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "你"}}

    assert _provider().parse_stream_chunk(delta, _req()) == "你"


def test_stream_ignores_thinking_and_tool_json_deltas() -> None:
    """thinking_delta 是「思考过程」，不该混进回答文本。"""
    thinking = {
        "type": "content_block_delta",
        "delta": {"type": "thinking_delta", "thinking": "hmm"},
    }
    tool_json = {
        "type": "content_block_delta",
        "delta": {"type": "input_json_delta", "partial_json": '{"a"'},
    }

    assert _provider().parse_stream_chunk(thinking, _req()) is None
    assert _provider().parse_stream_chunk(tool_json, _req()) is None


def test_stream_usage_merges_input_and_output_frames() -> None:
    """marker：`message_start` 给输入、`message_delta` 给输出，拼起来才是完整用量。"""
    provider = _provider()
    start = provider.parse_stream_usage(
        {"type": "message_start", "message": {"usage": {"input_tokens": 100, "output_tokens": 1}}},
        _req(),
    )
    end = provider.parse_stream_usage(
        {"type": "message_delta", "usage": {"output_tokens": 42}}, _req()
    )
    assert start is not None and end is not None

    merged = provider.merge_stream_usage(start, end)

    assert merged.prompt_tokens == 100
    assert merged.completion_tokens == 42


def test_default_merge_keeps_last_frame_for_openai_compat() -> None:
    """OpenAI 兼容协议只发一帧用量；默认钩子必须保持「后到覆盖」。"""
    from lab.core.cost import Usage
    from lab.providers.openai_compat import OpenAICompatProvider

    provider = OpenAICompatProvider(base_url="https://example.com", api_key="sk-test")
    first = Usage(prompt_tokens=1, completion_tokens=1)
    last = Usage(prompt_tokens=9, completion_tokens=9)

    assert provider.merge_stream_usage(first, last) == last


# ---------------------------------------------------------------- 端到端（假 HTTP）


class _FakeStreamResponse:
    """极简 httpx.Response：只实现流式路径用到的接口。"""

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_lines(self) -> Iterator[str]:
        yield from self._lines


class _FakeStreamClient:
    lines: list[str] = []
    last_json: dict[str, Any] = {}

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self) -> _FakeStreamClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def stream(self, method: str, url: str, **kwargs: Any) -> _FakeStreamResponse:
        type(self).last_json = kwargs.get("json", {})
        return _FakeStreamResponse(self.lines)


def test_complete_stream_yields_chunks_and_reports_merged_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跑一遍模板方法：文本按帧吐出，结束时把两帧用量拼成一条回调。"""
    _FakeStreamClient.lines = [
        'data: {"type":"message_start","message":{"usage":{"input_tokens":12,"output_tokens":1}}}',
        "",
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"你"}}',
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"好"}}',
        'data: {"type":"message_delta","usage":{"output_tokens":9}}',
        'data: {"type":"message_stop"}',
    ]
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeStreamClient)
    seen: list[StreamUsage] = []

    chunks = list(_provider().complete_stream(_req(stream=True), on_usage=seen.append))

    assert chunks == ["你", "好"]
    assert _FakeStreamClient.last_json["stream"] is True
    assert len(seen) == 1
    assert seen[0].usage.prompt_tokens == 12
    assert seen[0].usage.completion_tokens == 9
    assert seen[0].provider == "acme"


def test_http_error_is_mapped_to_app_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 2xx 走 `BaseProvider` 的统一异常映射（Anthropic 也复用那一套）。"""

    class _BoomClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> _BoomClient:
            return self

        def __exit__(self, *exc_info: object) -> None:
            return None

        def post(self, url: str, **kwargs: Any) -> httpx.Response:
            request = httpx.Request("POST", url)
            return httpx.Response(529, request=request, json={"error": "overloaded"})

    monkeypatch.setattr("lab.providers.base.httpx.Client", _BoomClient)

    from lab.core.errors import ProviderServerError as UpstreamError

    with pytest.raises(UpstreamError):
        _provider().complete(_req())


# ---------------------------------------------------------------- 边界分支


def test_stream_content_block_start_may_carry_initial_text() -> None:
    """`content_block_start` 可以自带一段文本（Anthropic 允许非空初始块）。"""
    frame = {"type": "content_block_start", "content_block": {"type": "text", "text": "开"}}

    assert _provider().parse_stream_chunk(frame, _req()) == "开"


def test_stream_content_block_start_for_tool_use_is_ignored() -> None:
    """工具块的 start 帧没有文本，别把它当空字符串塞进回答。"""
    frame = {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "t"}}

    assert _provider().parse_stream_chunk(frame, _req()) is None


def test_stream_chunk_ignores_non_delta_frames() -> None:
    assert _provider().parse_stream_chunk({"type": "message_stop"}, _req()) is None


def test_stream_usage_ignores_unknown_and_incomplete_frames() -> None:
    """`ping` 帧、以及 `message_start` 里没有 usage 的畸形帧都不该产出用量。"""
    provider = _provider()

    assert provider.parse_stream_usage({"type": "ping"}, _req()) is None
    assert provider.parse_stream_usage({"type": "message_start", "message": {}}, _req()) is None
    assert (
        provider.parse_stream_usage({"type": "message_delta", "usage": {"input_tokens": 3}}, _req())
        is None
    )


def test_tools_without_a_name_are_dropped() -> None:
    """无名工具发上去必然 400；过滤掉，全部被过滤时连 `tools` 字段都不发。"""
    tools = [{"type": "other"}, {"type": "function", "function": {"description": "无name"}}]

    _, _, body = _provider().build_request(_req(tools=tools))

    assert "tools" not in body


def test_content_blocks_from_the_history_are_flattened_to_text() -> None:
    """历史里可能是内容块数组（OpenAI 那边也允许），要拼成纯文本再发。"""
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "第一段"}, "第二段"]},
        {"role": "assistant", "content": [{"type": "text", "text": "好的"}]},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][0]["content"] == [{"type": "text", "text": "第一段第二段"}]
    assert body["messages"][1]["content"] == [{"type": "text", "text": "好的"}]


def test_tool_arguments_already_parsed_as_an_object_are_passed_through() -> None:
    """有的调用方直接给 dict；`_tool_input` 要原样传，不再序列化一次。"""
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "x", "type": "function", "function": {"name": "f", "arguments": {"a": 1}}}
            ],
        }
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][0]["content"][0]["input"] == {"a": 1}


def test_non_object_tool_arguments_wrap_under_value() -> None:
    """JSON 是合法但不是对象（`"1"` / `[1]`）时包一层，别让上游 400。"""
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "x", "type": "function", "function": {"name": "f", "arguments": "1"}}
            ],
        }
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][0]["content"][0]["input"] == {"value": 1}


def test_malformed_content_blocks_are_skipped() -> None:
    """非 dict 块、非字符串 text、无名 tool_use 都跳过，不抛 KeyError。"""
    data = {
        "content": [None, {"type": "text", "text": 5}, {"type": "tool_use"}],
        "stop_reason": "end_turn",
        "usage": {},
    }

    response = _provider().parse_response(data, _req())

    assert response.content == ""
    assert response.tool_calls is None


def test_usage_accepts_string_and_garbage_token_counts() -> None:
    """上游偶尔把 token 数写成字符串；转不动就记 0，别让整条响应 500。"""
    data = {
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": "12", "output_tokens": "abc", "cache_read_input_tokens": -3},
    }

    usage = _provider().parse_response(data, _req()).usage

    assert usage.prompt_tokens == 12  # 负数被夹到 0：12 + max(0, -3)
    assert usage.completion_tokens == 0
    assert usage.cached_tokens == 0


def test_usage_cached_never_exceeds_prompt() -> None:
    """缓存 token 比输入还多（上游口径变了）时要夹住，否则成本算成负数。"""
    data = {
        "content": [],
        "usage": {"input_tokens": 0, "cache_read_input_tokens": 40, "output_tokens": 1},
    }

    usage = _provider().parse_response(data, _req()).usage

    assert usage.cached_tokens <= usage.prompt_tokens


def test_json_schema_mode_tolerates_a_bad_response_format() -> None:
    """`response_format` 是外部传进来的，畸形时退化成一句指令而不是 500。"""
    _, _, body = _provider().build_request(_req(response_format={"type": "json_schema"}))

    assert "JSON" in body["system"]


def test_usage_float_and_negative_inputs_are_normalised() -> None:
    """上游给浮点 / 负数：一律夹成合法非负整数，别让 `Usage` 校验炸掉。"""
    data = {
        "content": [],
        "usage": {"input_tokens": 2.9, "output_tokens": None, "cache_creation_input_tokens": -5},
    }

    usage = _provider().parse_response(data, _req()).usage

    assert usage.prompt_tokens == 2
    assert usage.completion_tokens == 0


def test_merge_stream_usage_returns_the_chunk_when_nothing_accumulated() -> None:
    from lab.core.cost import Usage

    chunk = Usage(prompt_tokens=5, completion_tokens=1)

    assert _provider().merge_stream_usage(None, chunk) == chunk


def test_merge_stream_usage_keeps_the_larger_completion_and_clamps_cache() -> None:
    """输出取 max（两帧都可能是开局值）；cached 不能越过 prompt。"""
    from lab.core.cost import Usage

    merged = _provider().merge_stream_usage(
        Usage(prompt_tokens=10, completion_tokens=40, cached_tokens=10),
        Usage(prompt_tokens=0, completion_tokens=6, cached_tokens=0),
    )

    assert merged.prompt_tokens == 10
    assert merged.completion_tokens == 40
    assert merged.cached_tokens == 10


def test_non_dict_entries_in_the_tools_array_are_skipped() -> None:
    """`tools` 是外部传进来的（Agent 注册表 / MCP），坏条目跳过即可。"""

    class _Tool:
        pass

    _, _, body = _provider().build_request(_req(tools=["bogus", _Tool()]))

    assert "tools" not in body


def test_non_string_tool_arguments_become_an_empty_object() -> None:
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "x", "type": "function", "function": {"name": "f", "arguments": 42}}
            ],
        }
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert body["messages"][0]["content"][0]["input"] == {}


def test_message_without_content_is_dropped_not_sent_as_none() -> None:
    """`content` 缺字段时整条丢掉：空文本块会被上游 400，`str(None)` 更糟。"""
    _, _, body = _provider().build_request(_req(messages=[{"role": "user"}]))

    assert body["messages"] == []


def test_assistant_message_with_only_empty_text_is_dropped() -> None:
    """空 assistant 消息不产出内容块（`append` 的空列表分支）。"""
    messages = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": ""},
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    assert [m["role"] for m in body["messages"]] == ["user"]


def test_malformed_tool_calls_are_skipped() -> None:
    """`tool_calls` 里的坏条目（非 dict / 没有 function / 没有 name）逐条跳过。"""
    messages = [
        {
            "role": "assistant",
            "content": "好",
            "tool_calls": [
                "bogus",
                {"id": "a", "function": "不是字典"},
                {"id": "b", "type": "function", "function": {"name": ""}},
                {"id": "c", "type": "function", "function": {"name": "keep", "arguments": "{}"}},
            ],
        }
    ]

    _, _, body = _provider().build_request(_req(messages=messages))

    blocks = body["messages"][0]["content"]
    assert [block["type"] for block in blocks] == ["text", "tool_use"]
    assert blocks[1]["name"] == "keep"
    assert blocks[1]["id"] == "c"


def test_boolean_token_counts_are_converted() -> None:
    """JSON `true` 当 token 数：`isinstance(True, int)` 为真，要显式当 1 处理。"""
    data = {"content": [], "usage": {"input_tokens": True, "output_tokens": False}}

    usage = _provider().parse_response(data, _req()).usage

    assert usage.prompt_tokens == 1
    assert usage.completion_tokens == 0


def test_stream_surfaces_overload_error_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeStreamClient.lines = [
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"partial"}}',
        "event: error",
        'data: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}',
    ]
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeStreamClient)
    stream = _provider().complete_stream(_req(stream=True))
    assert next(stream) == "partial"
    with pytest.raises(ProviderServerError):
        next(stream)
