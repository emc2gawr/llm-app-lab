"""Pydantic 请求/响应模型；字段命名对齐 OpenAI Chat Completions。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Role = Literal["system", "user", "assistant"]


class ChatMessage(BaseModel):
    """一条对话消息。"""

    role: Role = Field(description="消息角色")
    content: str = Field(min_length=1, description="消息正文，空字符串不允许")


class ChatCompletionRequest(BaseModel):
    """OpenAI 兼容请求体的最小子集。"""

    model: str | None = Field(
        default=None,
        description="模型名；W2 只接一个部署，留空则用服务端默认模型",
    )
    messages: list[ChatMessage] = Field(min_length=1, description="至少一条消息")
    temperature: float = Field(default=0.7, ge=0.0, le=2.0, description="采样温度")
    max_tokens: int | None = Field(default=None, ge=1, description="最大生成 token 数")
    stream: bool = Field(default=False, description="true 时走 SSE 流式返回")
    # 关思考：推理模型默认先输出思考；None = 不表态（与之前一致），
    # False = 请上游别思考（上游不认时自动退回不关，不报错）。
    thinking: bool | None = Field(
        default=None,
        description="false 时请求上游关掉思考（只对推理模型有意义）",
    )
    # 打开网页搜索：服务端先搜 SearXNG，把结果插在最后一条用户消息之前；
    # 服务端没配 `WEB_SEARCH_BASE_URL` 时返回 409（错误码 web_search_unavailable）。
    web_search: bool | None = Field(
        default=None,
        description="true 时先搜网页再回答；搜索失败不阻断回答，原因放在响应的 web_search.error",
    )
    # ---- 对话模式的长上下文 ----
    # 上一次响应里的 `compaction.summary`：服务端插在 system 之后，让模型知道早期轮次。
    # 必须由客户端带回 —— 压缩只发生在请求那份历史副本里，不带就等于让模型静默失忆。
    context_summary: str | None = Field(
        default=None,
        description="上一次响应里的 compaction.summary；用来补回被压缩掉的早期轮次",
    )

    # ---- 预算手动覆盖（可选）----
    # 留空用默认值（不设步数上限 + 100 万 token + 同参重复 4 次 + 每步前主动压缩）。
    max_steps: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="工具循环步数上限；留空按默认（不设上限）",
    )
    token_budget: int | None = Field(
        default=None,
        ge=1_000,
        le=2_000_000,
        description="累计 token 上限；留空按默认（100 万，跑飞了才该撞上）",
    )
    max_repeats: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="同一工具+同一参数连续执行次数上限；留空按默认（4 次）",
    )
    # 压缩上限也能配：评测要「压 2 次就停」时不用改常量重装包。
    max_compactions: int | None = Field(
        default=None,
        ge=1,
        le=64,
        description="一轮对话最多压缩几次；留空按默认（24 次）",
    )


#: 用户能提交的审批结论。**故意不含 `cancelled` / `unavailable`** —— 那是服务端产生的，
#: 让客户端指定就等于把「服务端异常」伪装成「用户的选择」，审计会说谎。
#: 必须与 `lab.agent.approval.CLIENT_DECISIONS` 一致；有测试钉着。
ClientApprovalDecision = Literal["allowed-once", "rejected"]


class ApprovalDecisionRequest(BaseModel):
    """审批请求体：只有 `decision` 一个字段，**故意不含 `call_id` / 参数**。

    路由靠 URL 上的 `approval_id` 定位，调用参数在服务端；客户端回传只会引入漂移面。
    """

    decision: ClientApprovalDecision = Field(
        description="allowed-once 只放行这一次调用；rejected 拒绝",
    )


class UsageOut(BaseModel):
    """响应里的 token 用量与成本。"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float


class AssistantMessage(BaseModel):
    """助手回复消息。"""

    role: Literal["assistant"] = "assistant"
    content: str


class Choice(BaseModel):
    """一个候选回复。当前只生成一个。"""

    index: int = 0
    message: AssistantMessage
    finish_reason: str = "stop"


class ChatCompactionOut(BaseModel):
    """「这次请求的历史被压缩过」的说明。

    `summary` 是**唯一**一份被删轮次的副本，前端要存下来并在下次请求用
    `context_summary` 带回；`dropped` / `kept` 只用于展示（单位是消息条数）。
    """

    summary: str = Field(description="早期历史的摘要正文；下一次请求请原样带回")
    dropped: int = Field(ge=0, description="被摘要替换掉的消息条数")
    kept: int = Field(ge=0, description="原样保留在摘要之后的消息条数")


class WebSearchHit(BaseModel):
    """一条网页搜索结果。"""

    title: str
    url: str
    snippet: str


class WebSearchOut(BaseModel):
    """这次回答用到的网页搜索；`error` 非空时结果为空，但回答照常进行。"""

    action: Literal["search", "fetch"] = Field(
        default="search", description="search=搜关键词，fetch=读取某个链接"
    )
    query: str = Field(description="实际搜索的词（最后一条用户消息，截断到 200 字）")
    results: list[WebSearchHit] = Field(default_factory=list)
    elapsed_ms: int = Field(default=0, ge=0)
    truncated: bool = Field(default=False, description="读取正文时是否被截断（只对 fetch 有意义）")
    chars: int = Field(default=0, ge=0, description="读到的正文字符数（只对 fetch 有意义）")
    error: str | None = Field(default=None, description="搜索失败原因；成功时为 null")


class ChatCompletionResponse(BaseModel):
    """OpenAI 兼容的非流式响应。"""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    provider: str
    choices: list[Choice]
    usage: UsageOut
    # 只有真的压缩过历史才非空；OpenAI 协议里没有这个字段，多一个不影响兼容。
    compaction: ChatCompactionOut | None = None
    # 开了网页搜索才有；OpenAI 协议里没有这个字段，多一个不影响兼容。
    web_search: WebSearchOut | None = None


class DeltaMessage(BaseModel):
    """SSE 增量：`content` 可为空、`reasoning_content` 可缺席，只认 `content` 的老客户端照旧工作。"""

    content: str | None = None
    reasoning_content: str | None = None


class ChunkChoice(BaseModel):
    """流式响应里的一个 choice；finish_reason 只有最后一块才可能有值。"""

    index: int = 0
    delta: DeltaMessage
    finish_reason: str | None = None


class ChatCompletionChunk(BaseModel):
    """OpenAI 兼容的流式响应块（`chat.completion.chunk`）。"""

    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[ChunkChoice]
    # 只有收尾那一帧带：`choices` 是空数组，`usage` 是本轮真实用量（OpenAI 既有约定）。
    usage: UsageOut | None = None


class ExtractRequest(BaseModel):
    """结构化抽取请求；字段对外名 `schema`，内部叫 `json_schema` 以避开 Pydantic 的历史包袱。"""

    text: str = Field(min_length=1, description="待抽取的原文")
    json_schema: dict[str, Any] = Field(
        alias="schema",
        description="目标 JSON Schema；当前支持 type=object 的扁平对象",
    )
    temperature: float = Field(default=0.0, ge=0.0, le=2.0, description="抽取任务建议低温")
    max_tokens: int | None = Field(default=None, ge=1, description="最大生成 token 数")

    # 允许客户端用 `json_schema` 或 `schema` 两种名字传；OpenAPI 仍显示 `schema`。
    model_config = ConfigDict(populate_by_name=True)

    @field_validator("json_schema")
    @classmethod
    def _validate_json_schema(cls, value: dict[str, Any]) -> dict[str, Any]:
        """在请求入口就拦住不支持的 schema，避免调用模型后才发现无法校验。"""
        if value.get("type") != "object":
            raise ValueError("schema 的 type 必须是 object")
        properties = value.get("properties")
        if not isinstance(properties, dict) or not properties:
            raise ValueError("schema.properties 必须是非空对象")
        return value


class ExtractResponse(BaseModel):
    """结构化抽取响应：`data` 是已通过 Pydantic 校验的 JSON 对象。"""

    id: str
    object: Literal["extraction"] = "extraction"
    created: int
    model: str
    provider: str
    data: dict[str, Any]
    usage: UsageOut
