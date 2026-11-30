"""W2-D1/D2：Pydantic 请求/响应模型。

为什么单独一层 schema：
- 校验与业务解耦：非法请求在进入 `LLMClient` 之前就被 422 拦掉；
- 同一份模型自动生成 OpenAPI 文档（`/docs`）；
- 字段命名对齐 OpenAI Chat Completions，客户端改个 `base_url` 就能接进来。
"""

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
    # 关思考：推理模型默认先输出一段思考再给正文，前端把这段也展示了；
    # 不想付这份钱/时间时传 false，服务端会请求上游别思考。
    #   None（默认）= 不表态，行为与之前完全一致；
    #   False       = 关（上游不认这个参数时自动退回不关，不会报错）。
    thinking: bool | None = Field(
        default=None,
        description="false 时请求上游关掉思考（只对推理模型有意义）",
    )
    # ---- 对话模式的长上下文 ----
    # 上一次响应里 `compaction.summary` 的值。服务端会把它插在 system 之后、
    # 正文之前，让模型知道「早期轮次发生了什么」。
    #
    # 为什么由客户端带回来：压缩发生在我们这一侧的历史副本里，请求一结束那份
    # 副本就没了。下一次请求的历史由前端重新拼，如果前端已经把被摘要覆盖的
    # 轮次过滤掉却不带摘要，模型就会莫名其妙地失忆 —— 而且**不会报错**，
    # 表现只是「它忘了前面说的」。
    context_summary: str | None = Field(
        default=None,
        description="上一次响应里的 compaction.summary；用来补回被压缩掉的早期轮次",
    )

    # ---- 预算手动覆盖（可选，一般不需要）----
    # 服务端只有**一套**预算（不设步数上限 + 100 万 token + 同参重复 4 次 +
    # 每步前主动压缩），没有「模式开关」：`/v1/agent/chat` 就是这条链路，
    # 一问一答的对话走 `/v1/chat/completions`，压根不进这个循环。
    #
    # 留空 = 用那套默认值。有值则以此为准（仍受下面的上界约束）。
    # 保留这三个字段而不是全收进常量：评测和排查需要「只跑 2 步看护栏对不对」
    # 这种精确控制，靠改常量做不出来。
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
    # 为什么这一项也要能配：压缩上限和「不限步数」是一组取值（见
    # `lab.agent.compaction.DEFAULT_MAX_COMPACTIONS`）。评测要「压 2 次就停，
    # 看兜底那条路对不对」时，改常量就得重装一次包。
    max_compactions: int | None = Field(
        default=None,
        ge=1,
        le=64,
        description="一轮对话最多压缩几次；留空按默认（24 次）",
    )


#: 用户能提交的审批结论。**故意不含 `cancelled` / `unavailable`** ——
#: 那两种是服务端产生的（超时、断开、内部异常）。让客户端能指定它们，
#: 就等于让客户端把"服务端内心异常"伪装成"用户的选择"，审计记录会说谎。
#: 必须与 `lab.agent.approval.CLIENT_DECISIONS` 一致；有测试钉着这一条。
ClientApprovalDecision = Literal["allowed-once", "rejected"]


class ApprovalDecisionRequest(BaseModel):
    """`POST /v1/agent/approvals/{id}` 的请求体。

    只有 `decision` 一个字段，**没有 `call_id` / 参数**：路由靠 URL 上的
    `approval_id` 找人，而"批准的是哪次调用、参数是什么"在服务端早就有
    （`ApprovalBroker` 的 `_owners` 记着 `call_id`）。让客户端回传参数只会
    引入"客户端说的参数和服务端要执行的参数不是一个"的漂移面 —— 那正是
    DSH `refs/approval.md:53` 明确避免的东西。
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

    `summary` 必须回传前端：它是**唯一**一份记录了被删掉那些轮次的副本，
    丢了就真丢了。所以这个字段不是日志，是数据 —— 前端要存下来，
    下一次请求用 `context_summary` 带回来。

    `dropped` / `kept` 只用于展示（「较早的 N 条已摘要」），单位是**消息条数**
    而不是轮次：一个单元可能包含一条 assistant 加若干条 tool 结果。
    """

    summary: str = Field(description="早期历史的摘要正文；下一次请求请原样带回")
    dropped: int = Field(ge=0, description="被摘要替换掉的消息条数")
    kept: int = Field(ge=0, description="原样保留在摘要之后的消息条数")


class ChatCompletionResponse(BaseModel):
    """OpenAI 兼容的非流式响应。"""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    provider: str
    choices: list[Choice]
    usage: UsageOut
    # 只有真的压缩过历史才非空。OpenAI 协议里没有这个字段，多一个不影响兼容
    # （客户端不认识就当没看见），但前端靠它知道「这里丢过东西」。
    compaction: ChatCompactionOut | None = None


class DeltaMessage(BaseModel):
    """SSE 增量消息：本次新生成的一小段正文，或一小段思考过程。

    `content` 允许为空、`reasoning_content` 允许缺席：思考期间只有后者，
    不转发思考的协议只有前者。只认 `content` 的老客户端照旧能工作。
    """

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
    # 只有收尾那一帧带：`choices` 是空数组，`usage` 是本轮真实用量。
    # 这是 OpenAI 的既有约定，客户端不认识这一帧可以直接忽略。
    usage: UsageOut | None = None


class ExtractRequest(BaseModel):
    """结构化抽取请求：原文 + 目标 JSON Schema。

    字段 `json_schema` 对外暴露的名字是 `schema`（JSON Schema 的惯用叫法），
    因为 `schema` 在 Pydantic 里有历史包袱，内部改用 `json_schema` 避免冲突。
    """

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
