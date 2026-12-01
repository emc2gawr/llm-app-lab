/**
 * 对话页与「会话存档」之间的两个纯函数：存进去怎么摊平，读出来怎么复原。
 *
 * 单独一个文件、只放纯函数，是因为这两件事都值得单独读一遍：
 * - `toSavePayload`：界面上的 `turns` → 后端 `PUT` 的请求体；
 * - `fromDetail`：后端 `GET` 的响应 → 界面上的 `turns`。
 *
 * 中间那层 `meta` 是**前端自己定义的形状**（`TurnMeta`）被原样存进
 * `chat_messages.meta`（JSONB）。后端不解释它，只保管。所以恢复时必须自己
 * 做一遍防御式读取 —— 库里的 JSON 可能来自旧版本前端，字段少几个不该让整页崩。
 */

import {
  readTodos,
  type AgentApprovalOutcome,
  type AgentStopReason,
  type ConversationDetail,
} from "@/lib/api"
import type { ChatTurn, ToolStep, TurnMeta } from "@/features/chat/use-chat"

/** 标题用首条提问的前这么多字。侧栏一行放得下，再长也没意义。 */
const TITLE_CHARS = 30

/**
 * 生成会话 id（uuid v4）。
 *
 * 为什么要有兜底：`crypto.randomUUID()` **只在安全上下文可用**（https 或
 * localhost）。这个应用常见的一种跑法是「后端监听 0.0.0.0，用手机连局域网
 * IP 打开」—— 那是 http + 非 localhost，`crypto.randomUUID` 直接是 undefined，
 * 点「新建对话」会抛 `TypeError`。用它自己的 `getRandomValues` 手搓一个 v4，
 * 再退一步用 Math.random（uuid 在这里只是主键，不是安全令牌）。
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

/** 侧栏标题：首条用户提问的前 30 字；一句话都没有时给个中性占位。 */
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
 * 库里读出来的单条工具轨迹 → `ToolStep`。
 *
 * 这是**最容易被忘掉的一处**：`meta` 存进 JSONB 时是强转过去的（见文件尾部
 * `toSavePayload`），写的时候 TypeScript 一声不响；读的时候如果不在白名单里
 * 加一个字段，刷新页面后轨迹就静默消失了 —— 界面上只是「折叠区不见了」，
 * 既不报错也没日志。所以新增任何落库字段都必须同时改这里。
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
    // 落库发生在这一轮结束之后（见文件头的 `toSavePayload`），所以从库里
    // 读出来的轨迹一定是跑完的 —— 老版本没有这个字段，缺省按 true 读，
    // 否则 `tool-steps.tsx` 会把十几步全默认展开（一次任务摊开十几屏）。
    settled: record.settled !== false,
    ok: record.ok === true,
    blocked: record.blocked === true,
    content: asString(record.content) ?? "",
    error: asString(record.error) ?? null,
    durationMs: asNumber(record.durationMs) ?? 0,
    // 旧版本存下的轨迹没有这个字段，`?? null` 就是"这次调用不需要审批"。
    approval: asApprovalOutcome(record.approval),
    // 思考链：老会话没有这个字段，缺省空串。不写进白名单的话，
    // 刷新页面后折叠区里的思考会静默消失（界面上只是少几行）。
    reasoning: asString(record.reasoning) ?? "",
    todos: readTodos(record.todos),
  }
}

/**
 * 落库的思考过程上限（字符）。流式期间 `use-chat.ts` 也按 20,000 截尾
 * （`slice(-20000)`），两边同一个数：否则「当场看到的」和「刷新后看到的」
 * 会是两个长度，用户会以为丢了内容。
 *
 * 截**尾**而不是截头：思考通常先列计划、结论在最后；把结论留下更有用。
 */
const THINKING_LIMIT = 20_000

const APPROVAL_OUTCOMES: readonly AgentApprovalOutcome[] = [
  "allowed-once",
  "rejected",
  "cancelled",
  "unavailable",
]

/**
 * 库里的审批结局 → 联合类型。
 *
 * 认不出的一律当 `null`：宁可界面上少写一句"为什么没执行"，也不能因为库里
 * 存了一个未来版本的取值就让整段轨迹读不出来（`readStep` 会整条丢掉）。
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
 * 库里读出来的 `meta` → `TurnMeta`。
 *
 * 字段缺一个就当没有（`undefined`），不补默认值也不抛错：这条消息的正文本来
 * 就已经在列表里了，为了一个统计数字把整通对话读不出来是不划算的。
 * 唯一的例外是 `mode` 和 `latencyMs` —— 它们决定元信息行排版（`流式` / `非流式`
 * 与耗时是必显项），缺了就填最保守的值。
 */
function readMeta(raw: Record<string, unknown> | null): TurnMeta | undefined {
  if (!raw) {
    return undefined
  }
  const meta: TurnMeta = {
    // 三态是互斥的，用"认得出才算"的写法：库里出现一个没见过的 mode 时
    // 退化成 `stream` 而不是崩掉 —— 那只是元信息行少一个词。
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
  // 累计压缩次数。读不回来这个角标在刷新页面后就凭空消失了，而那正好是
  // 用户最需要它的时候（重开旧对话，想知道它到底被压缩过几轮）。
  // 0 也当没有：0 次和「这条老消息当时还没这功能」在界面上是同一件事。
  const compactions = asNumber(raw.compactions)
  if (compactions !== undefined && compactions > 0) {
    meta.compactions = compactions
  }
  const todos = readTodos(raw.todos)
  if (todos.length > 0) {
    meta.todos = todos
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
      // 消息 id 只用来当 React key，本地再生成一次即可 —— 用它自己的
      // 数据库自增 id 会让「重新载入同一通对话」产生与上一份不同的 key 集合，
      // 白白让所有气泡重挂一遍。
      id: `saved-${message.id}-${newConversationId().slice(0, 8)}`,
      role: message.role,
      content: message.content,
    }
    const meta = readMeta(message.meta)
    if (meta) {
      turn.meta = meta
      // 思考块渲染读的是 `turn.reasoning`（流式路径也写这里），不是 meta。
      // 读回时复制一份，渲染层就不必区分「刚说完的」和「从库里读出来的」。
      if (meta.reasoning) {
        turn.reasoning = meta.reasoning
      }
    }
    return turn
  })
}

/**
 * 一条消息要落库的 `meta`：原样保留 `turn.meta`，再补上这一轮的思考过程。
 *
 * 为什么思考不直接放进 `TurnMeta.steps[].reasoning`：纯聊天没有工具步，
 * 一轮里没有任何 `steps`，思考就永远存不下来。后端把 `meta` 当不透明 JSONB
 * 保管，所以这里是唯一需要改的地方。
 */
function buildMeta(turn: ChatTurn): Record<string, unknown> | null {
  const reasoning = turn.role === "assistant" ? (turn.reasoning ?? "").trim() : ""
  if (!turn.meta && reasoning.length === 0) {
    return null
  }
  const meta = turn.meta ? { ...(turn.meta as unknown as Record<string, unknown>) } : {}
  if (reasoning.length > 0) {
    meta.reasoning = reasoning.slice(-THINKING_LIMIT)
  }
  return meta
}

/**
 * 界面上的 `turns` → `PUT` 的请求体。
 *
 * 空正文的消息**要留着**：那是用户中途停止时的那半句，`meta.incomplete` 记着
 * 它没说完。后端也按「有正文或有 meta 就留」过滤，两边一致 —— 但真正把它
 * 排除出上下文的是 `use-chat.ts` 的 `buildHistory()`，不是这里。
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
