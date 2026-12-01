"""W1-D5：Provider 抽象层（照 LiteLLM `BaseConfig` 的两个契约）。

核心思想（见 PATTERNS.md 第 1 节）：
- `build_request` 是纯函数：统一请求 → (url, headers, body)，不发网络
- `parse_response` 只做翻译：厂商 JSON → 统一 `LLMResponse`
- `complete` 是模板方法：固定「发请求 + 计时 + 异常映射 + 算成本」流程
- `complete_stream` 是流式模板方法：SSE 逐行解析成文本增量，异常映射与 complete 一致
- `complete_stream` 收尾时用 `StreamUsage` 回传用量：上游最后一帧带 usage，
  拿到就交给调用方记账；客户端中途断开时拿不到，就不回传（不猜）
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from lab.core.config import Settings, get_settings
from lab.core.cost import Usage, try_estimate_cost
from lab.core.errors import (
    ProviderConnectionError,
    ProviderError,
    ProviderServerError,
    ProviderTimeoutError,
    RateLimitError,
)


@dataclass
class LLMRequest:
    """统一的调用请求：所有 provider 都接收这个结构。"""

    # 为什么是 Any 而不是 str：工具调用轮的 `assistant` 消息要带 `tool_calls`
    # （值是对象数组），`tool` 消息要带 `tool_call_id`，都不再是 str。
    messages: list[dict[str, Any]]
    model: str
    temperature: float = 0.7
    max_tokens: int | None = None
    stream: bool = False
    # OpenAI 兼容的 structured output 开关，例如 {"type": "json_object"}。
    # 放在统一请求里而不是 API 层，保证所有 provider 都能复用同一套模板方法。
    response_format: dict[str, Any] | None = None
    # W7：Function Calling 的工具清单（OpenAI 的 `tools` 数组）。
    # 不传 = 不带工具，与 W1–W6 的行为完全一致。
    tools: list[dict[str, Any]] | None = None
    # 要不要让模型思考（只对推理模型有意义）。
    #   None（默认）= 不表态，一个字都不往上游加 —— 与加这个字段之前完全一致；
    #   False       = 请求上游关掉思考（DeepSeek 认 `{"thinking": {"type": "disabled"}}`）；
    #   True        = 不额外发字段：推理模型默认就在思考，非推理模型收到
    #                 `{"type": "enabled"}` 反而可能报错。
    # 名字跟上游字段一致（`thinking`），排障时 grep 一次就能对上。
    thinking: bool | None = None


class StreamPiece(str):
    """流式输出的一片内容：本体是正文（空串表示"这一片只有思考"）。

    为什么继承 `str` 而不是写个 dataclass：`complete_stream()` 原来的契约就是
    `Iterator[str]`，调用方有 `"".join(...)`、`== ["你", "好"]` 这类用法，写单测
    也拿字符串断言。继承之后 `piece == "你"`、`"".join(stream)` 照旧成立，
    只有需要区分「这是正文还是思考」的地方才读 `.reasoning`。

    推理模型（DeepSeek 的 flash / pro 这类）会先在 `delta.reasoning_content`
    里吐几十上百片"心里话"，`delta.content` 一直是 null，直到思考结束才出正文。
    两者分开传，客户端才能在思考期就显示点东西 —— 早先只转发正文，思考期整段
    静默，看起来就是"首字延迟特别长"。
    """

    reasoning: str

    def __new__(cls, text: str = "", reasoning: str = "") -> StreamPiece:
        piece = super().__new__(cls, text)
        piece.reasoning = reasoning
        return piece


@dataclass(frozen=True)
class ToolCall:
    """模型请求的一次工具调用。

    `arguments` 故意保留成**原始 JSON 字符串**，不在 provider 层解析：
    模型偶尔会给出坏 JSON（缺引号、尾逗号），解析失败要交给上层用
    `json_repair` 兜底并把错误喂回模型自纠错，而不是在这里抛异常把整轮打断。
    """

    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    """统一的调用结果：所有 provider 都返回这个结构。"""

    content: str
    model: str
    provider: str
    usage: Usage
    cost_usd: float = 0.0
    latency_ms: int = 0
    raw: dict[str, Any] | None = None
    # W7：模型要求的工具调用。可能一次多个，调用方必须全部执行并逐一回填
    # `tool_call_id`——少回填一个上游会直接 400。
    tool_calls: list[ToolCall] | None = None
    # 上游的 `finish_reason`（"stop" / "tool_calls" / "length" …）。
    # 注意不能用 `content` 是否为空判断有没有工具调用：实测两者会同时非空。
    finish_reason: str | None = None
    # 推理模型的思考链（非流式响应里的 `message.reasoning_content`）。
    # 任务模式的决策轮是非流式的，但思考链照样有 —— 不取出来，界面上就
    # 只剩「调了工具」，看不到「为什么调」。空串表示上游没给。
    reasoning: str = ""


@dataclass(frozen=True)
class StreamUsage:
    """流式调用收尾时回传给调用方的用量。

    为什么不复用 `LLMResponse`：流式没有"一条完整响应"，文本是逐块吐出去的，
    只有最后一帧才带 usage。`model` 故意保留 provider 前缀（如
    `acme/gpt-4o-mini`），因为 `estimate_cost` 用这个键查价格表；
    对外展示时由调用方自己 `_display_model`。
    """

    usage: Usage
    model: str
    provider: str
    cost_usd: float = 0.0


# 流式用量回调：拿到就调一次；没有 usage 的厂商不会调。
UsageCallback = Callable[[StreamUsage], None]


def _raise_if_context_overflow(status: int, response: httpx.Response, url: str) -> None:
    """把 400/413 响应体交给 `classify_status` 判定；是超窗就抛出去。

    单独一层的理由：`classify_status` 在 `openai_compat` 里（协议细节该留在
    协议层），但两个模板方法都要用，而 `base` 不能反向 import 子类。
    读响应体要防着点：极少数失败响应没有 body，`httpx.Response.text` 在
    没有 content 时返回空串，不会抛。

    万一读 body 本身出错（连接已断、流已被消费），就当认不出来 —— 抛
    `UnicodeDecodeError` 出去会把「上游返回 400」变成「解码失败」，
    与这里要做的事毫无关系。
    """
    try:
        body = response.text
    except Exception:  # noqa: BLE001 - 读不到 body 就当普通 400 处理
        return
    from lab.providers.openai_compat import classify_status

    classify_status(status, body, request_url=url)


def _int_or_zero(value: object) -> int:
    """宽松转 int：上游偶尔给字符串或 None，别让脏字段把整个流打断。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


class BaseProvider(ABC):
    """所有 provider 的基类。子类只需实现两个翻译方法。"""

    name: str = "base"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    #: 上游「不认这个字段」的典型状态码。
    _REJECTED_PAYLOAD_STATUS: frozenset[int] = frozenset({400, 422})

    def _retry_body_without_thinking(
        self, status: int, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        """上游不认 `thinking` 时，返回去掉该字段的请求体；否则返回 None。

        为什么不写死只发 DeepSeek：provider 地址是用户自己配的，同一个键在别家
        可能不存在 —— 有的网关忽略未知字段，有的直接 400/422。**关思考是优化，
        不该让整轮对话失败**，所以先带上、被拒就摘掉重来一次。只重试一次，
        避免把「上游一直在拒」变成死循环。
        """
        if status not in self._REJECTED_PAYLOAD_STATUS or "thinking" not in body:
            return None
        return {key: value for key, value in body.items() if key != "thinking"}

    def _post_json(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        """POST 一个 JSON 请求；`thinking` 被上游拒了就摘掉它重来一次。"""
        retried = False
        while True:
            try:
                with httpx.Client(timeout=self._http_timeout()) as client:
                    resp = client.post(url, headers=headers, json=body)
                    resp.raise_for_status()
                    return resp.json()
            except httpx.HTTPStatusError as exc:
                stripped = (
                    None
                    if retried
                    else self._retry_body_without_thinking(exc.response.status_code, body)
                )
                if stripped is None:
                    raise
                body = stripped
                retried = True

    def _http_timeout(self) -> httpx.Timeout:
        """W3-D1：连接超时和读超时分开。

        - connect：TCP/TLS 握手，通常 5 秒内能完成；
        - read：等上游返回数据，长上下文/慢模型需要更久；
        - write/pool 用同一个读超时兜底，避免 httpx 默认的 5 秒误伤。
        """
        return httpx.Timeout(
            self.settings.effective_read_timeout_s,
            connect=self.settings.connect_timeout_s,
        )

    @abstractmethod
    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        """把统一请求翻译成 (url, headers, body)。必须是纯函数，不发请求。"""

    @abstractmethod
    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        """把厂商 JSON 响应翻译成统一 LLMResponse。"""

    def parse_stream_chunk(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """把一条 SSE data 翻译成文本增量；默认按 OpenAI 兼容格式解析。

        厂商协议不同时（例如 Anthropic 的 event 类型），子类覆盖这个方法即可，
        不用重写整个流式模板方法。
        """
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        return content if isinstance(content, str) else None

    def parse_stream_reasoning(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """从一块 SSE 数据里取出思考过程增量；没有就返回 None。

        默认按 OpenAI 兼容的 `delta.reasoning_content` 读（DeepSeek 用的就是
        这个名字）。不认识的协议自然返回 None，行为与转发思考之前完全一致。
        """
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        reasoning = delta.get("reasoning_content")
        return reasoning if isinstance(reasoning, str) and reasoning else None

    def complete(self, req: LLMRequest) -> LLMResponse:
        """模板方法：子类只填翻译，发请求/计时/异常/成本都在这里统一处理。"""
        url, headers, body = self.build_request(req)
        started = time.perf_counter()

        try:
            data = self._post_json(url, headers, body)
        # 注意顺序：TimeoutException 是 RequestError 的子类，必须先捕获
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            # 超窗要抢在通用 ProviderError 之前认出来：它的处理方式完全不同
            # （压缩历史重试，而不是降级到别的 provider）。
            _raise_if_context_overflow(status, exc.response, url)
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游连接失败", detail=str(exc)) from exc

        response = self.parse_response(data, req)
        response.latency_ms = int((time.perf_counter() - started) * 1000)
        # 宽松计价：自定义 provider 的模型不在价格表里，成本记 0 而不是 502。
        response.cost_usd = try_estimate_cost(req.model, response.usage)[0]
        return response

    def parse_stream_usage(self, data: dict[str, Any], req: LLMRequest) -> Usage | None:
        """从一块 SSE 数据里取出 usage；不是 usage 帧就返回 None。

        默认按 OpenAI 兼容格式解析：`usage` 与 `choices` 同级，出现在最后一帧
        （那一帧 `choices` 是空数组）。厂商协议不同时子类覆盖本方法即可。
        """
        raw = data.get("usage")
        if not isinstance(raw, dict):
            return None
        prompt_tokens = _int_or_zero(raw.get("prompt_tokens"))
        completion_tokens = _int_or_zero(raw.get("completion_tokens"))
        # DeepSeek 用 prompt_cache_hit_tokens；OpenAI 用 prompt_tokens_details.cached_tokens
        cached_tokens = _int_or_zero(raw.get("prompt_cache_hit_tokens"))
        if not cached_tokens:
            details = raw.get("prompt_tokens_details")
            if isinstance(details, dict):
                cached_tokens = _int_or_zero(details.get("cached_tokens"))
        # Usage 构造时会校验 cached <= prompt；先夹一下，别让脏数据把流打断
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=min(cached_tokens, prompt_tokens),
        )

    def merge_stream_usage(self, accumulated: Usage | None, chunk: Usage) -> Usage:
        """把一帧用量并进累计值；默认「后到的整帧覆盖前面的」。

        OpenAI 兼容协议只在最后一帧给一次完整用量，覆盖就是正确行为。
        协议把用量**拆成多帧**上报时（Anthropic 的 `message_start` 给输入、
        `message_delta` 给输出），子类覆盖本方法做拼装 —— 这样「怎么拼」
        留在协议层，「怎么读流」继续留在模板方法里。
        """
        return chunk

    def complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """流式模板方法：发 SSE 请求，逐块 yield 文本增量。

        SSE 协议长这样（每行一个字段，空行分隔事件）：
            data: {"choices":[{"delta":{"content":"你"}}]}
            data: {"choices":[],"usage":{"prompt_tokens":33,...}}
            data: [DONE]

        两个说明：
        1. 异常映射必须放在生成器内部——函数体在第一次 next() 时才执行，
           调用 `complete_stream()` 本身不会发请求。
        2. `stream_options.include_usage` 是显式向 OpenAI/vLLM 要 usage 的开关；
           DeepSeek 即使不传也会在最后一帧给。给了就用 `on_usage` 回传，
           没给就算了——流式拿不到用量时宁可不说，也不猜。
        """
        url, headers, body = self.build_request(req)
        stream_body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        last_usage: Usage | None = None
        retried = False

        try:
            # 循环只为一件事：上游不认 `thinking` 时摘掉它重来一次。
            while True:
                try:
                    with httpx.Client(timeout=self._http_timeout()) as client:
                        with client.stream("POST", url, headers=headers, json=stream_body) as resp:
                            resp.raise_for_status()
                            for line in resp.iter_lines():
                                if not line:
                                    continue  # 空行只是事件分隔符
                                if not line.startswith("data:"):
                                    continue  # 忽略 event: / id: / 注释行
                                data_text = line[len("data:") :].strip()
                                if data_text == "[DONE]":
                                    break
                                try:
                                    data = json.loads(data_text)
                                except json.JSONDecodeError as exc:
                                    raise ProviderError(
                                        "上游流式数据不是合法 JSON", detail=data_text[:200]
                                    ) from exc
                                usage = self.parse_stream_usage(data, req)
                                if usage is not None:
                                    last_usage = self.merge_stream_usage(last_usage, usage)
                                    continue
                                # 思考过程先转发：推理模型在正文之前可能安静好几秒，
                                # 这期间界面必须能显示"它在想"，否则就是"首字很慢"。
                                reasoning = self.parse_stream_reasoning(data, req)
                                if reasoning:
                                    yield StreamPiece(reasoning=reasoning)
                                text = self.parse_stream_chunk(data, req)
                                if text:
                                    yield StreamPiece(text=text)
                    break
                except httpx.HTTPStatusError as exc:
                    stripped = (
                        None
                        if retried
                        else self._retry_body_without_thinking(
                            exc.response.status_code, stream_body
                        )
                    )
                    if stripped is None:
                        raise
                    stream_body = {
                        **stripped,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    }
                    retried = True
        # 与 complete 相同的异常映射顺序：TimeoutException 是 RequestError 的子类
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游流式请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            _raise_if_context_overflow(status, exc.response, url)
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游流式连接失败", detail=str(exc)) from exc

        # 只有流正常走完才回传：中途报错或客户端断开时没有可靠 usage。
        if last_usage is not None and on_usage is not None:
            on_usage(
                StreamUsage(
                    usage=last_usage,
                    model=req.model,
                    provider=self.name,
                    cost_usd=try_estimate_cost(req.model, last_usage)[0],
                )
            )
