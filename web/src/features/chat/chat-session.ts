/**
 * 会话存档的两个纯函数：`toSavePayload` 摊平落库、`fromDetail` 防御式读回。
 */

import {
  readTodos,
  type AgentApprovalOutcome,
  type AgentStopReason,
  type ConversationDetail,
  type WebSearchHit,
} from "@/lib/api"
import type { ChatPart, ChatTurn, ToolStep, TurnMeta } from "@/features/chat/use-chat"

/** 标题用首条提问的前这么多字。侧栏一行放得下，再长也没意义。 */
const TITLE_CHARS = 30

/**
 * 生成会话 id（uuid v4）；`crypto.randomUUID` 只在安全上下文可用，http + 局域网 IP 打开时是 undefined。
 */
export function newConversationId(): string {
  const webCrypto = globalThis.crypto
  if (webCrypto && typeof webCrypto.randomUUID === "function") {
    return webCrypto.randomUUID()
  }
  const bytes = new Uint8Array(16)
  if (webCrypto && typeof webCrypto.getRandomValues === "function") {
    webCrypto.getRandomValues(bytes)
  } else {
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = Math.floor(Math.random() * 256)
    }
  }
  // 版本位与变体位，见 RFC 4122 §4.4。
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-")
}

  /** 侧栏标题：首条用户提问的前 30 字；没有提问时为空串。 */
export function titleFromTurns(turns: ChatTurn[]): string {
  const first = turns.find((turn) => turn.role === "user")
  if (!first) {
    return ""
  }
  const text = first.content.replace(/\s+/g, " ").trim()
  if (text.length <= TITLE_CHARS) {
    return text
  }
  return `${text.slice(0, TITLE_CHARS)}…`
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined
}

function asNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined
}

/**
 * 库里单条工具轨迹 → `ToolStep`；白名单漏字段不会报错，只会让刷新后轨迹静默消失。
 */
function readStep(raw: unknown): ToolStep | undefined {
  if (!raw || typeof raw !== "object") {
    return undefined
  }
  const record = raw as Record<string, unknown>
  const toolCallId = asString(record.toolCallId)
  const toolName = asString(record.toolName)
  // 这两个缺任意一个，这条轨迹就没法显示也没法配对，直接当没有。
  if (!toolCallId || !toolName) {
    return undefined
  }
  return {
    step: asNumber(record.step) ?? 0,
    toolCallId,
    toolName,
    arguments: asString(record.arguments) ?? "",
    // 落库只发生在回合结束后，读出来的轨迹一定已 settled；老版本缺字段按 true，否则会全展开。
    settled: record.settled !== false,
    ok: record.ok === true,
    blocked: record.blocked === true,
    content: asString(record.content) ?? "",
    error: asString(record.error) ?? null,
    durationMs: asNumber(record.durationMs) ?? 0,
    // 旧版本存下的轨迹没有这个字段，`?? null` 就是"这次调用不需要审批"。
    approval: asApprovalOutcome(record.approval),
    // 思考链：老会话没有该字段，缺省空串；不写进白名单刷新后就静默消失。
    reasoning: asString(record.reasoning) ?? "",
    todos: readTodos(record.todos),
  }
}

/**
 * 落库的思考过程上限（字符）；`use-chat.ts` 流式也按同一个数截尾（留结论）。
 */
const THINKING_LIMIT = 20_000

/** 片段落库时的体积上限：思考留尾部，联网只留前几条结果与短摘要，别让一条消息把 JSONB 顶大。 */
const PART_TEXT_LIMIT = 8_000
const PART_RESULTS_LIMIT = 10
const PART_SNIPPET_LIMIT = 200

/** 这一轮的可见片段 → 可落库的 JSON；思考留结论，联网块保留动作、耗时与截断信息。 */
function packParts(parts: ChatPart[] | undefined): Record<string, unknown>[] | undefined {
  if (!parts || parts.length === 0) {
    return undefined
  }
  return parts.map((part) =>
    part.kind === "thinking"
      ? { kind: "thinking", text: part.text.slice(-PART_TEXT_LIMIT) }
      : {
          kind: "search",
          report: {
            action: part.report.action,
            query: part.report.query.slice(0, 200),
            results: part.report.results.slice(0, PART_RESULTS_LIMIT).map((hit) => ({
              title: hit.title.slice(0, 120),
              url: hit.url,
              snippet: hit.snippet.slice(0, PART_SNIPPET_LIMIT),
            })),
            elapsedMs: part.report.elapsedMs,
            truncated: part.report.truncated,
            chars: part.report.chars,
            error: part.report.error ? part.report.error.slice(0, 300) : null,
          },
        }
  )
}

function readHit(raw: unknown): WebSearchHit | undefined {
  if (!raw || typeof raw !== "object") {
    return undefined
  }
  const record = raw as Record<string, unknown>
  const url = asString(record.url)
  if (!url) {
    return undefined
  }
  return { title: asString(record.title) ?? url, url, snippet: asString(record.snippet) ?? "" }
}

/** 库里的片段 → `ChatPart`；认不出的一律丢掉，别让一条坏数据把整轮渲染拖垮。 */
function readPart(raw: unknown): ChatPart | undefined {
  if (!raw || typeof raw !== "object") {
    return undefined
  }
  const record = raw as Record<string, unknown>
  if (record.kind === "thinking") {
    const text = asString(record.text)
    return text ? { kind: "thinking", text } : undefined
  }
  if (record.kind === "search") {
    const report = record.report
    if (!report || typeof report !== "object") {
      return undefined
    }
    const saved = report as Record<string, unknown>
    const results = Array.isArray(saved.results)
      ? saved.results.map(readHit).filter((hit): hit is WebSearchHit => hit !== undefined)
      : []
    return {
      kind: "search",
      report: {
        action: saved.action === "fetch" ? "fetch" : "search",
        query: asString(saved.query) ?? "",
        results,
        elapsedMs: asNumber(saved.elapsedMs) ?? 0,
        truncated: saved.truncated === true,
        chars: asNumber(saved.chars) ?? 0,
        error: asString(saved.error) ?? null,
      },
    }
  }
  return undefined
}

function readParts(raw: unknown): ChatPart[] | undefined {
  if (!Array.isArray(raw)) {
    return undefined
  }
  const parts = raw.map(readPart).filter((part): part is ChatPart => part !== undefined)
  return parts.length > 0 ? parts : undefined
}

const APPROVAL_OUTCOMES: readonly AgentApprovalOutcome[] = [
  "allowed-once",
  "rejected",
  "cancelled",
  "unavailable",
]

/**
 * 库里的审批结局 → 联合类型；认不出的一律 `null`，不能让未来取值把整条轨迹读没。
 */
function asApprovalOutcome(value: unknown): AgentApprovalOutcome | null {
  if (typeof value !== "string") {
    return null
  }
  return APPROVAL_OUTCOMES.find((item) => item === value) ?? null
}

function readSteps(raw: unknown): ToolStep[] | undefined {
  if (!Array.isArray(raw)) {
    return undefined
  }
  const steps = raw
    .map((item) => readStep(item))
    .filter((item): item is ToolStep => item !== undefined)
  return steps.length > 0 ? steps : undefined
}

function readStopReason(raw: unknown): AgentStopReason | undefined {
  if (raw === "final" || raw === "max_steps" || raw === "token_budget") {
    return raw
  }
  return undefined
}

/**
 * 库里的 `meta` → `TurnMeta`：缺字段就当没有，不抛错（正文已经在列表里）。
 */
function readMeta(raw: Record<string, unknown> | null): TurnMeta | undefined {
  if (!raw) {
    return undefined
  }
  const meta: TurnMeta = {
    // 认不出的 mode 退化成 `stream`，元信息行最多少一个词。
    mode: raw.mode === "agent" ? "agent" : raw.mode === "once" ? "once" : "stream",
    requestId: asString(raw.requestId) ?? null,
    latencyMs: asNumber(raw.latencyMs) ?? 0,
  }
  const model = asString(raw.model)
  if (model) {
    meta.model = model
  }
  const provider = asString(raw.provider)
  if (provider) {
    meta.provider = provider
  }
  const chars = asNumber(raw.chars)
  if (chars !== undefined) {
    meta.chars = chars
  }
  // 思考过程：老会话没有这个字段，缺省不设（面板不显示即可）。
  const reasoning = asString(raw.reasoning)
  if (reasoning) {
    meta.reasoning = reasoning
  }
  if (raw.incomplete === true) {
    meta.incomplete = true
  }
  const at = asNumber(raw.at)
  if (at !== undefined) {
    meta.at = at
  }
  const steps = readSteps(raw.steps)
  if (steps) {
    meta.steps = steps
  }
  const stopReason = readStopReason(raw.stopReason)
  if (stopReason) {
    meta.stopReason = stopReason
  }
  // 累计压缩次数；0 与「老消息没这功能」在界面上一致，都当没有。
  const compactions = asNumber(raw.compactions)
  if (compactions !== undefined && compactions > 0) {
    meta.compactions = compactions
  }
  const todos = readTodos(raw.todos)
  if (todos.length > 0) {
    meta.todos = todos
  }
  const parts = readParts(raw.parts)
  if (parts) {
    meta.parts = parts
  }
  const usage = raw.usage
  if (usage && typeof usage === "object") {
    const record = usage as Record<string, unknown>
    const promptTokens = asNumber(record.prompt_tokens)
    const completionTokens = asNumber(record.completion_tokens)
    const totalTokens = asNumber(record.total_tokens)
    if (
      promptTokens !== undefined &&
      completionTokens !== undefined &&
      totalTokens !== undefined
    ) {
      meta.usage = {
        prompt_tokens: promptTokens,
        completion_tokens: completionTokens,
        total_tokens: totalTokens,
        cost_usd: asNumber(record.cost_usd) ?? 0,
      }
    }
  }
  return meta
}

/** 后端 `/v1/chat/conversations/{id}` → 界面上的消息列表。 */
export function fromDetail(detail: ConversationDetail): ChatTurn[] {
  return detail.messages.map((message) => {
    const turn: ChatTurn = {
      // id 只做 React key：用库里的自增 id 会让重新载入时所有气泡重挂一遍。
      id: `saved-${message.id}-${newConversationId().slice(0, 8)}`,
      role: message.role,
      content: message.content,
    }
    const meta = readMeta(message.meta)
    if (meta) {
      turn.meta = meta
      // 读回时复制到 turn.reasoning：渲染层与流式路径读到同一处。
      if (meta.reasoning) {
        turn.reasoning = meta.reasoning
      }
      if (meta.parts) {
        turn.parts = meta.parts
      }
    }
    return turn
  })
}

/**
 * 一条消息要落库的 `meta`：原样保留 `turn.meta`，再补上本轮思考过程（纯聊天没有 steps）。
 */
function buildMeta(turn: ChatTurn): Record<string, unknown> | null {
  const reasoning = turn.role === "assistant" ? (turn.reasoning ?? "").trim() : ""
  const parts = turn.role === "assistant" ? packParts(turn.parts) : undefined
  if (!turn.meta && reasoning.length === 0 && !parts) {
    return null
  }
  const meta = turn.meta ? { ...(turn.meta as unknown as Record<string, unknown>) } : {}
  if (reasoning.length > 0) {
    meta.reasoning = reasoning.slice(-THINKING_LIMIT)
  }
  if (parts) {
    meta.parts = parts
  }
  return meta
}

/**
 * 界面 `turns` → `PUT` 请求体，全量覆盖；空正文但带 `meta` 的消息要留着（中途停止的半句）。
 */
export function toSavePayload(
  turns: ChatTurn[],
  options: { title: string; model: string | null }
): {
  title: string
  model: string | null
  messages: {
    role: "user" | "assistant"
    content: string
    meta: Record<string, unknown> | null
  }[]
} {
  return {
    title: options.title,
    model: options.model,
    messages: turns.map((turn) => ({
      role: turn.role,
      content: turn.content,
      meta: buildMeta(turn),
    })),
  }
}
