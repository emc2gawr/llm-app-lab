/**
 * 后端 API 出口层。
 *
 * 三个设计约束（都来自交接文档 §7.2，改动前先看那节）：
 *
 * 1. **路径是根相对**。`fetch("/v1/ask")` 而不是 `fetch(`${base}/v1/ask`)`。
 *    开发期由 vite 的 proxy 转发，生产期由 FastAPI 在根路径挂载；两种形态下
 *    后端路由都长在根上，所以前端不需要知道 vite 的 base（`/app/`）前缀。
 *    把 base 拼进来反而会在开发期 404。
 *
 * 2. **token 只从 localStorage 读**，绝不写死。没配 token 时不发这个头，
 *    让后端回 401，由 UI 引导用户去填——而不是发一个空 token 让后端困惑。
 *
 * 3. **错误一律归一成 `ApiError`，业务分支看 `code` 不看 HTTP 状态码**。
 *    原因：同一个 HTTP 500 可能是 config_error 也可能是 internal_error，
 *    前者该告诉用户"配置有问题"，后者只能显示"服务内部错误"。
 */

const TOKEN_STORAGE_KEY = "lab.apiToken"

/**
 * 任何受保护请求收到 401 时广播的事件名。
 *
 * 为什么用浏览器事件而不是 React context：`request()` 是纯函数、跑在组件树之外，
 * 拿不到 hook；而 401 的处理方只有一个（控制台的令牌门）。用事件把两者解耦，
 * 比在 api 层塞一个全局回调变量干净。聊天页不监听它，行为不变。
 */
export const TOKEN_CHALLENGE_EVENT = "lab:token-challenge"

// ---------------------------------------------------------------------------
// 类型：与后端 Pydantic 模型一一对应，字段名不做任何改名。
// 改这里的字段名前，先确认后端真的改了——否则是静默 undefined。
// ---------------------------------------------------------------------------

export type ErrorCode =
  | "invalid_request"
  | "unauthorized"
  | "config_error"
  // W12：一个 provider 都没配。409 而不是 500 —— 服务是健康的，只是还没配，
  // 前端拿到它应该直接把人引到设置页，而不是显示「服务器错误」。
  | "no_model_configured"
  | "unknown_model"
  | "conversation_not_found"
  | "provider_error"
  | "provider_server_error"
  | "provider_connection"
  | "provider_timeout"
  | "rate_limit"
  | "concurrency_limit"
  | "extraction_error"
  | "unsupported_format"
  | "document_too_large"
  | "parse_error"
  | "empty_text_layer"
  | "encrypted_document"
  | "embedding_error"
  | "embedding_not_configured"
  | "ocr_not_configured"
  | "rerank_error"
  | "rerank_not_configured"
  | "index_params_mismatch"
  | "invalid_provider"
  | "provider_conflict"
  | "provider_not_found"
  | "invalid_working_directory"
  /** 审批登记处没初始化（应用没走正常启动流程，只有直接构造 app 时才会发生）。 */
  | "approval_unavailable"
  | "working_directory_not_found"
  | "directory_picker_unavailable"
  | "directory_picker_busy"
  // W8-F2：MCP 服务器配置。填错 command/transport 是 422，重名 409，找不到 404。
  | "invalid_mcp_server"
  | "mcp_server_conflict"
  | "mcp_server_not_found"
  // 设置弹窗「向量与精排」：填的组合不合法是 422，设置文件坏到读不出来是 503。
  | "invalid_rag_settings"
  | "rag_settings_unavailable"
  | "app_error"
  | "internal_error"

export type ErrorBody = {
  code: ErrorCode
  message: string
  request_id: string
  detail?: unknown
}

export type Usage = {
  prompt_tokens: number
  completion_tokens: number
  cached_tokens?: number
  total_tokens: number
  cost_usd: number
}

export type ChatRole = "system" | "user" | "assistant"

export type ChatMessage = {
  role: ChatRole
  content: string
}

export type ChatCompletionResponse = {
  id: string
  object: string
  created: number
  model: string
  provider: string
  choices: Array<{
    index: number
    message: { role: string; content: string }
    finish_reason: string | null
  }>
  usage: Usage
  /**
   * 非流式：这次请求里是否压缩过历史。`null` / 缺省 = 没压缩。
   *
   * 流式走 `context_compacted` 帧，两条路径都必须拿得到 —— 否则非流式模式
   * 下压缩一次之后摘要就丢了，下一轮又把超长的原文整段发上去，压缩白做。
   */
  compaction?: ContextCompaction | null
}

export type ChatCompletionChunk = {
  id: string
  object: string
  created: number
  model: string
  choices: Array<{
    index: number
    /**
     * 推理模型（DeepSeek 的 flash / pro 这类）会先在 `reasoning_content` 里
     * 吐几十片"心里话"，此时 `content` 是 null。两者必须分开看：把它当正文
     * 拼进去，回答里就会混进模型的自我嘀咕。
     */
    delta: { content?: string | null; reasoning_content?: string | null }
    finish_reason: string | null
  }>
  /** 只有收尾那一帧带（此时 `choices` 是空数组），其余帧为 null。 */
  usage?: Usage | null
}

export type ExtractionResponse = {
  id: string
  object: string
  created: number
  model: string
  provider: string
  data: Record<string, unknown>
  usage: Usage
}

export type DocumentOut = {
  document_id: string
  filename: string
  doc_type: string
  page_count: number
  chunk_count: number
  status: "indexed" | "skipped"
  created: boolean
  embedded_count: number
  reused_count: number
  took_ms: number
}

/**
 * `GET /v1/documents` 里的一行。
 *
 * `display_name` 是去掉内容寻址前缀的可读名（`3e67fc1a9977715a-smoke-rag.pdf`
 * → `smoke-rag.pdf`）：那 16 位十六进制是存储细节，不是文件身份，不该出现在
 * 列表的第一列。
 *
 * `size_bytes` 可以为 null —— 原文件已不在磁盘上时为 null（实测 22 份文档里
 * 17 份是这种状态，早期是 CLI 直接索引的）。界面显示 `—`，不是 `0 B`。
 */
export type DocumentListItem = {
  document_id: string
  filename: string
  display_name: string
  /** 小写后缀名，不含点：`pdf` / `docx` / `pptx` / `png`。空串表示没有后缀。 */
  suffix: string
  size_bytes: number | null
  page_count: number
  chunk_count: number
  status: string
  created_at: string
}

export type DocumentList = {
  documents: DocumentListItem[]
  total: number
}

export type DocumentDeleted = {
  deleted: string
  deleted_chunks: number
}

export type SearchMode = "vector" | "bm25" | "hybrid"

export type SearchHit = {
  /** `chunks.id`，后端是整型自增主键（`rag_schemas.py` 里 `chunk_id: int`）。 */
  chunk_id: number
  document_id: string
  filename: string
  doc_type: string
  page: number
  distance: number | null
  score: number | null
  vector_rank: number | null
  lexical_rank: number | null
  matched_by: "vector" | "bm25" | "both"
  rerank_score: number | null
  section: string | null
  kind: "text" | "table" | "notes"
  content: string
}

export type RerankInfo = {
  applied: boolean
  /**
   * 实际调用的重排模型名；没生效时为 null。
   *
   * 为什么要有这个字段：`RERANK_PROVIDER=local` 时真正干活的是
   * `local_rerank_model`，界面上照着配置显示 `qwen3-rerank` 会长期显示一个
   * 从来没被调用过的名字。后端从客户端对象上取这个名字并回传，前端只负责显示。
   */
  model: string | null
  candidates: number
  took_ms: number
  tokens: number
  overlap: number
  reason: string | null
}

export type SearchResponse = {
  query: string
  top_k: number
  /**
   * embedding 模型名；`mode=bm25` 时为 null。
   *
   * 纯关键词模式根本没调用 embedding，那时候回一个模型名是在说谎 ——
   * 界面上要能区分「这次没向量化」和「向量化用了这个模型」。
   */
  model: string | null
  provider: string
  mode: SearchMode
  dim: number
  took_ms: number
  hits: SearchHit[]
  rerank: RerankInfo | null
}

export type Citation = {
  index: number
  /** `chunks.id`，整型（`ask_schemas.py` 的 `AskCitationOut.chunk_id` 也是 int）。 */
  chunk_id: number
  document_id: string
  filename: string
  doc_type: string
  page: number
  section: string | null
  quote: string
  distance: number | null
}

export type AskResponse = {
  question: string
  answer: string
  abstained: boolean
  reason: string | null
  citations: Citation[]
  invalid_citations: number[]
  uncited: boolean
  no_evidence: boolean
  usage: Usage
  /** 生成段用的模型（真正被调用的那个，已去掉 provider 前缀）。 */
  model: string
  provider: string
  /**
   * 检索段用的 embedding 模型；`mode=bm25` 时为 null（那次没有向量化）。
   *
   * 与上面的 `model` 是两个不同的模型：`model` 是「谁写的这段回答」，
   * 这个是「这段话是拿谁算出来的向量去检索的」。合成一个字段就再也分不清了。
   */
  embedding_model: string | null
  mode: SearchMode
  /**
   * 精排元信息。
   *
   * 注意：这里不是 `boolean`。请求侧的 `rerank` 是开关，响应侧的 `rerank`
   * 是 `RerankMeta | null` —— 后端用这份元信息回答"这次到底排没排、
   * 排了几条、花了多少 ms 和 token"，正是"+15.3pp 换 21 倍延迟"的取证材料。
   */
  rerank: RerankInfo | null
  took_ms: number
  session_id: string
  turn_index: number
  intent: "knowledge" | "chat"
  rewritten_question: string | null
}

export type ModelUsage = {
  requests: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  cost_usd: number
  /**
   * 成本从哪来：`price_table` = 价格表里查到了；`none` = 没收录。
   * 旧后端没有这个字段，所以是可选的 —— 缺省时退回按金额判断。
   */
  cost_source?: "price_table" | "none"
}

export type RecentUsage = {
  request_id: string
  route: string
  model: string
  provider: string
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  cost_usd: number
  latency_ms: number
  total_tokens: number
  /**
   * 成本从哪来（W13.1）：`price_table` = 价格表里有这个模型；`none` = 没收录，
   * 界面要写「未收录价格」而不是 `$0.000000`。和 `ModelUsage` 同一个判断。
   */
  cost_source?: "price_table" | "none"
  /**
   * 记账时刻（Unix 纪元秒）。
   *
   * 语义边界：流式那条记的是**收尾**时刻（usage 在最后一帧才拿到），不是首字时刻；
   * 单次调用的快慢仍看 `latency_ms`，两者不是一回事。
   */
  created_at: number
}

export type UsageSnapshot = {
  requests: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  total_tokens: number
  cost_usd: number
  by_model: Record<string, ModelUsage>
  recent: RecentUsage[]
  /**
   * 落盘历史（D1）的当前页明细。`recent` 是**进程内**环形缓冲（重启归零），
   * `events` 是 SQLite 里的历史（保留 30 天）—— 两者口径不同，别混用。
   */
  events?: UsageEvent[]
  /** 满足筛选条件的历史总条数，用来显示「总计」并判断能不能再往前翻。 */
  history_total?: number
  has_more?: boolean
  /** 下一页的游标（`before_id`）；`has_more` 为 false 时是 null。 */
  next_before_id?: number | null
}

/**
 * 一条落盘的调用记录 = 进程内 `RecentUsage` + 数据库主键。
 *
 * `id` 是自增主键，也是游标分页的锚点：按 `id DESC` 取，`before_id` 取比它小的。
 */
export type UsageEvent = RecentUsage & { id: number }

export type UsageHistoryQuery = {
  route?: string
  model?: string
  provider?: string
  /** 起始时间（Unix 纪元秒），含。 */
  since?: number
  /** 截止时间（Unix 纪元秒），含。 */
  until?: number
  limit?: number
  before_id?: number
}

export type UsageHistoryResponse = Pick<
  UsageSnapshot,
  "events" | "history_total" | "has_more" | "next_before_id"
>

export type ResilienceSnapshot = {
  circuit_breakers: Record<string, string>
  concurrency: {
    max_concurrency: number
    in_flight: number
    queue_timeout_s: number
  }
  timeouts: {
    connect_s: number
    read_s: number
  }
}

export type HealthPayload = {
  status: string
  service: string
  version: string
  /**
   * 后端有没有配 `API_TOKEN`。
   *
   * 没配时 `require_token` 直接放行，设置里就不该出现「访问令牌」那一栏
   * （填了不影响任何请求）；配了才出现 —— 否则用户 401 之后在界面里
   * 找不到任何地方填令牌，只能开 devtools 手写 localStorage。
   */
  auth_required: boolean
}

// ---------------------------------------------------------------------------
// 错误
// ---------------------------------------------------------------------------

/**
 * 所有失败的统一形态。
 *
 * `code` 是后端的错误码（网络层失败时用 `network_error` 这种本地码补位）；
 * `requestId` / `detail` 用于把问题定位到服务端日志的某一行。
 */
export class ApiError extends Error {
  readonly code: ErrorCode | "network_error" | "aborted"
  readonly status: number
  readonly requestId: string | null
  readonly detail: unknown

  constructor(
    code: ApiError["code"],
    message: string,
    options: { status?: number; requestId?: string | null; detail?: unknown } = {}
  ) {
    super(message)
    this.name = "ApiError"
    this.code = code
    this.status = options.status ?? 0
    this.requestId = options.requestId ?? null
    this.detail = options.detail ?? null
  }

  /**
   * 只有这两类错误值得给用户看 request_id：
   * 其余错误（如 401、invalid_request）原因已经写在 message 里，
   * 再堆一个 id 只是噪音。
   */
  get isOpaqueFailure(): boolean {
    return this.code === "internal_error" || this.code === "config_error"
  }

  /** 给用户看的文案。内部错误不透传后端 message，避免泄漏实现细节。 */
  get displayMessage(): string {
    if (this.isOpaqueFailure) {
      return "服务内部错误，已记录"
    }
    return this.message || "请求失败"
  }
}

function isErrorBody(value: unknown): value is { error: Partial<ErrorBody> } {
  return (
    typeof value === "object" &&
    value !== null &&
    "error" in value &&
    typeof (value as { error: unknown }).error === "object" &&
    (value as { error: unknown }).error !== null
  )
}

/**
 * 把任意失败响应转成 ApiError。
 *
 * 不用 `response.ok` 分流而先尝试解析 JSON body：FastAPI 的错误处理器
 * 连 422 都是统一错误形状，先读 body 才能拿到 `code` 和 `request_id`。
 */
async function toApiError(response: Response): Promise<ApiError> {
  let parsed: unknown = null
  try {
    parsed = await response.json()
  } catch {
    // 不是 JSON（例如网关返回 HTML 502 页），走下面的兜底。
  }

  if (isErrorBody(parsed)) {
    const body = parsed.error
    return new ApiError(
      (body.code as ErrorCode) ?? "internal_error",
      body.message ?? `HTTP ${response.status}`,
      {
        status: response.status,
        requestId: body.request_id ?? response.headers.get("X-Request-ID"),
        detail: body.detail,
      }
    )
  }

  // 兜底：响应里没有结构化错误体，说明请求很可能没到后端 ——
  // Vite 代理 / 反向代理在连不上上游时会直接回一张 HTML 错误页（502/503/504）。
  //
  // 这种情况必须按「连不上后端」处理，不能归到 internal_error：后者被
  // displayMessage 统一遮蔽成「服务内部错误，已记录」，会把真正的原因
  // （后端没启动 / 端口不通）从界面上抹掉，用户只会以为是服务挂了。
  // 注意真实的 503 结构化错误（concurrency_limit）已经在上面的分支处理掉了，
  // 走到这里的一定是非 JSON 的网关页。
  const requestId = response.headers.get("X-Request-ID")
  if (
    response.status === 502 ||
    response.status === 503 ||
    response.status === 504
  ) {
    return new ApiError("network_error", "无法连接到后端服务", {
      status: response.status,
      requestId,
    })
  }

  // 其余没有错误体的响应，至少把 HTTP 状态和 request id 留下来。
  return new ApiError("internal_error", `HTTP ${response.status}`, {
    status: response.status,
    requestId,
  })
}

// ---------------------------------------------------------------------------
// token
// ---------------------------------------------------------------------------

export function getApiToken(): string {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) ?? ""
  } catch {
    // 隐私模式 / 禁用 storage 时不能让整个应用崩掉。
    return ""
  }
}

export function setApiToken(token: string): void {
  try {
    const trimmed = token.trim()
    if (trimmed) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, trimmed)
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY)
    }
  } catch {
    // 同上：写不进去就只当本次会话没配 token。
  }
}

export function hasApiToken(): boolean {
  return getApiToken().length > 0
}

export const MODEL_STORAGE_KEY = "lab.selectedModel"

/**
 * 问答页的模型选择。
 *
 * 与对话页分开存（`lab.selectedModel`）不是洁癖：两个页面的模型是**两个不同
 * 决定**——「聊天我想用便宜的」和「问答我想用准的」完全可以不一样。共用一个
 * key 的话，在对话页换个模型会把问答页的选择一起改掉，而用户在问答页看不到
 * 那个控件被改过。
 */
export const ASK_MODEL_STORAGE_KEY = "lab.askModel"

/**
 * 上次选的模型。存本地而不是服务端：这是「这台机器上我习惯用哪个」的偏好，
 * 不是需要跨设备同步的配置，也不该进 usage 账本。
 *
 * 三个函数都吞异常：`localStorage` 在隐私模式 / 禁用 cookie 的浏览器里会抛，
 * 那时只当「本次会话没选模型」，不能因此让整页崩掉。
 */
export function readStoredModel(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? ""
  } catch {
    return ""
  }
}

export function writeStoredModel(key: string, model: string): void {
  try {
    const trimmed = model.trim()
    if (trimmed) {
      window.localStorage.setItem(key, trimmed)
    } else {
      window.localStorage.removeItem(key)
    }
  } catch {
    // 同 token：写不进去就只当本次会话没选模型。
  }
}

/** 对话页的选择。 */
export function getStoredModel(): string {
  return readStoredModel(MODEL_STORAGE_KEY)
}

export function setStoredModel(model: string): void {
  writeStoredModel(MODEL_STORAGE_KEY, model)
}

/** 问答页的选择。 */
export function getStoredAskModel(): string {
  return readStoredModel(ASK_MODEL_STORAGE_KEY)
}

export function setStoredAskModel(model: string): void {
  writeStoredModel(ASK_MODEL_STORAGE_KEY, model)
}
function authHeaders(): Record<string, string> {
  const token = getApiToken()
  // 没配就不发这个头：让后端正常回 401，UI 才知道"该去设置"。
  return token ? { "X-API-Token": token } : {}
}

// ---------------------------------------------------------------------------
// 基础请求
// ---------------------------------------------------------------------------

type RequestOptions = {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
  query?: Record<string, string | number | boolean | null | undefined>
  body?: unknown
  signal?: AbortSignal
}

/**
 * 拼查询串。`undefined` / `null` 直接跳过，所以调用处可以放心传可选字段，
 * 不需要自己判断"这个参数该不该出现"。
 */
function buildQuery(
  query: RequestOptions["query"]
): string {
  if (!query) {
    return ""
  }
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined) {
      continue
    }
    search.set(key, String(value))
  }
  const encoded = search.toString()
  return encoded ? `?${encoded}` : ""
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { ...authHeaders() }
  let body: BodyInit | undefined

  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json"
    body = JSON.stringify(options.body)
  }

  let response: Response
  try {
    response = await fetch(`${path}${buildQuery(options.query)}`, {
      method: options.method ?? "GET",
      headers,
      body,
      signal: options.signal,
    })
  } catch (error) {
    // AbortError 是用户主动取消，不是故障，单独一个 code 让调用处可以静默忽略。
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "请求已取消")
    }
    throw new ApiError("network_error", "无法连接到后端服务")
  }

  if (!response.ok) {
    if (response.status === 401) {
      // 令牌没带或不对：广播出去，控制台的令牌门退回输入状态。
      // P1 之后每个页面都会发请求，逐个 catch 必然漏，这里一处解决。
      window.dispatchEvent(new Event(TOKEN_CHALLENGE_EVENT))
    }
    throw await toApiError(response)
  }

  // 204 之类没有 body 的响应，调用处通常不关心返回值。
  if (response.status === 204) {
    return undefined as T
  }

  return (await response.json()) as T
}

// ---------------------------------------------------------------------------
// 具体接口
// ---------------------------------------------------------------------------

/** 健康检查。不需要 token——它同时用来判断"后端活没活"和"token 对不对"。 */
export function fetchHealth(signal?: AbortSignal): Promise<HealthPayload> {
  return request<HealthPayload>("/healthz", { signal })
}

/**
 * Prometheus 文本指标。
 *
 * 刻意不走 `request()`：这个端点返回 `text/plain` 而不是 JSON，
 * 用 `response.json()` 解析会直接炸。前端只负责原样展示。
 */
export async function fetchMetrics(signal?: AbortSignal): Promise<string> {
  let response: Response
  try {
    response = await fetch("/metrics", { signal })
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "请求已取消")
    }
    throw new ApiError("network_error", "无法连接到后端服务")
  }
  if (!response.ok) {
    throw await toApiError(response)
  }
  return await response.text()
}

/**
 * 进程内累计用量与最近调用明细。
 *
 * `recent` 放在第二个参数而不是第一个，是为了不打破既有调用点
 * `fetchUsage(controller.signal)`；省略时后端默认 20 条。
 */
export function fetchUsage(
  signal?: AbortSignal,
  recent?: number
): Promise<UsageSnapshot> {
  return request<UsageSnapshot>("/admin/usage", { query: { recent }, signal })
}

/**
 * 调用历史（落盘，D1）：同一份 `/admin/usage`，只是要 `events` 而不是 `recent`。
 *
 * 传 `recent: 0` 让后端别把进程内那 20 条也塞进来 —— 日志页不用它们，
 * 多传一截只是让响应变大。
 */
export function fetchUsageHistory(
  query: UsageHistoryQuery = {},
  signal?: AbortSignal
): Promise<UsageHistoryResponse> {
  return request<UsageHistoryResponse>("/admin/usage", {
    query: { ...query, recent: 0 },
    signal,
  })
}

export function fetchResilience(
  signal?: AbortSignal
): Promise<ResilienceSnapshot> {
  return request<ResilienceSnapshot>("/admin/resilience", { signal })
}

// ---------------------------------------------------------------------------
// 审计日志（只读）
// ---------------------------------------------------------------------------

/**
 * 审计统计：每个动作多少条，以及动作/结局的闭集。
 *
 * 闭集由后端给（`lab.audit.ACTIONS` / `OUTCOMES`），界面不硬编码：
 * 后端加一个动作而这里忘了同步时，那个动作在筛选框里永远选不出来。
 * `counts` 只出现「至少有一条」的动作，所以它不能当闭集用。
 */
export type AuditStats = {
  counts: Record<string, number>
  actions: string[]
  outcomes: string[]
}

export function fetchAuditStats(signal?: AbortSignal): Promise<AuditStats> {
  return request<AuditStats>("/admin/audit/stats", { signal })
}

/** 一条审计记录。字段与 `lab.audit.AuditEvent` 一一对应（`at` 是 UTC ISO 串）。 */
export type AuditEvent = {
  id: number | null
  at: string
  action: string
  outcome: string
  target: string
  detail: string
  request_id: string
  data: Record<string, unknown>
}

/**
 * 一页审计。
 *
 * `count` 是**本页条数**不是总数：后端刻意不数全表（审计表会一直长，
 * `COUNT(*)` 在大表上会随历史线性变慢，而这个接口打开审计页就会调）。
 * 想显示「共多少条」只能用 `AuditStats.counts` 求和 —— 那是 `GROUP BY` 的结果。
 */
export type AuditList = {
  events: AuditEvent[]
  count: number
  has_more: boolean
  /** 下一页游标（本页最后一条的 id）；`null` = 没有更早的了。 */
  next_before_id: number | null
}

export type AuditQuery = {
  action?: string
  outcome?: string
  target?: string
  limit?: number
  before_id?: number
}

export function fetchAudit(
  query: AuditQuery = {},
  signal?: AbortSignal
): Promise<AuditList> {
  return request<AuditList>("/admin/audit", {
    query: {
      action: query.action,
      outcome: query.outcome,
      target: query.target,
      limit: query.limit,
      before_id: query.before_id,
    },
    signal,
  })
}

// ---------------------------------------------------------------------------
// 模型目录与自定义 provider
// ---------------------------------------------------------------------------

export type ModelEntry = {
  id: string
  object: string
  owned_by: string
  /** 价格表里认不认识这个模型。不认识时成本是 0，界面要显示「未计价」。 */
  priced: boolean
}

export type ModelListResponse = {
  object: string
  data: ModelEntry[]
}

/**
 * provider 的公开形态：**没有 api_key**。
 *
 * `has_key` 表示填过密钥，`key_hint` 只给末四位（`sk-…a1b2`）。
 * 这两个字段是「只写不读」的唯一出口：界面能显示「配过了」和「大概是哪一把」，
 * 但永远拿不回明文。
 */
export type ProviderPublic = {
  id: string
  label: string
  base_url: string
  protocol: string
  has_key: boolean
  key_hint: string
  models: string[]
  created_at: number
  /** 余额查询配置；`null` = 这家不查询（请求前后都不会打外部接口）。 */
  balance: BalanceConfigPublic | null
}

/**
 * 余额查询配置（W13）。
 *
 * `preset` 决定账单接口的形状（one-api 类中转站 / DeepSeek 官方 / 自定义），
 * `per_unit` 负责最小单位换算（分 → 美元是 100）。它挂在 provider 上而不是
 * 全局：余额是**每把 key** 的属性，换一家中转站就换一个账号。
 */
export type BalanceConfigPublic = {
  preset: string
  unit: string
  /** 仅 custom：余额接口地址；`/` 开头的相对路径会拼 `base_url`。 */
  url: string
  /** 仅 custom：JSON 点路径，例如 `data.balance`。 */
  path: string
  per_unit: number
}

/** 「查询余额」的结果。`ok:false` 不是错误码，是旁路功能没读到数。 */
export type ProviderBalanceReading = {
  provider_id: string
  configured: boolean
  ok: boolean
  amount?: number
  unit?: string
  at?: number
  detail?: string
}

export type BalanceWindow = {
  first: number | null
  last: number | null
  spent: number | null
  samples: number
  /** 窗口内充值过：`spent` 是负数，不能当花费读。 */
  recharged: boolean
}

export type ProviderBalanceOverview = {
  provider_id: string
  label: string
  unit: string
  latest_amount: number | null
  latest_at: number | null
  window: BalanceWindow
}

/** 单次调用的余额差 —— **近似**：并发请求会互相污染（见后端 `lab.balance`）。 */
export type BalancePair = {
  request_id: string
  provider_id: string
  unit: string
  spent: number
  at: number
  approximate: boolean
}

export type BalanceOverview = {
  window_hours: number
  providers: ProviderBalanceOverview[]
  recent: BalancePair[]
}

export type ProviderListResponse = {
  providers: ProviderPublic[]
  /** 内置 provider 名，自定义不能用（否则会劫持 .env 的密钥）。 */
  reserved_ids: string[]
  protocols: string[]
  max_models: number
}

export type ProviderInput = {
  id: string
  label: string
  base_url: string
  protocol: string
  api_key: string
  models: string[]
  /** 不传 = 不查询；PATCH 里传 `null` 才是「关掉」（区别于「没提到」）。 */
  balance?: BalanceConfigPublic | null
}

/** PATCH 的语义：字段为 undefined 表示不改；api_key 留空也等于不改。 */
export type ProviderPatchInput = Partial<Omit<ProviderInput, "id">>

export type DiscoverModelsResponse = {
  models: string[]
  /** 非空表示没问到（地址错 / 密钥错 / 上游不是 OpenAI 兼容）。 */
  error: string | null
}

/** 索引与精排当前用的是哪个模型。只读——换索引模型要重建全部向量。 */
export type IndexInfoResponse = {
  embedding_provider: string
  embedding_model: string
  dim: number
  rerank_enabled: boolean
  rerank_provider: string | null
  rerank_model: string | null
}

/** 内置（`.env` 指定的那个）+ 全部自定义 provider 的模型，给选择器用。 */
export function fetchModels(signal?: AbortSignal): Promise<ModelListResponse> {
  return request<ModelListResponse>("/v1/models", { signal })
}

/**
 * 索引与精排的当前配置。
 *
 * 为什么不复用 `/v1/search` 响应里的 `model` / `dim`：那几个字段只有在「真的
 * 检索了一次」之后才有值，而检索页在空状态下也要能说清楚「你现在的向量是谁算的」。
 */
export function fetchIndexInfo(signal?: AbortSignal): Promise<IndexInfoResponse> {
  return request<IndexInfoResponse>("/v1/index-info", { signal })
}
export function fetchProviders(
  signal?: AbortSignal
): Promise<ProviderListResponse> {
  return request<ProviderListResponse>("/admin/providers", { signal })
}

/**
 * 调整渠道展示顺序（`providers.json` 的数组顺序就是显示顺序）。
 *
 * 传整份 id 列表而不是「把 A 挪到 B 前面」：相对指令在并发写时会互相踩，
 * 整份顺序幂等，后端按它重排后一次写回。
 */
export function reorderProviders(
  ids: string[],
  signal?: AbortSignal
): Promise<ProviderListResponse> {
  return request<ProviderListResponse>("/admin/providers/order", {
    method: "PUT",
    body: { ids },
    signal,
  })
}

export function createProvider(
  input: ProviderInput,
  signal?: AbortSignal
): Promise<{ provider: ProviderPublic }> {
  return request<{ provider: ProviderPublic }>("/admin/providers", {
    method: "POST",
    body: input,
    signal,
  })
}

export function updateProvider(
  providerId: string,
  patch: ProviderPatchInput,
  signal?: AbortSignal
): Promise<{ provider: ProviderPublic }> {
  return request<{ provider: ProviderPublic }>(
    `/admin/providers/${encodeURIComponent(providerId)}`,
    { method: "PATCH", body: patch, signal }
  )
}

export function deleteProvider(
  providerId: string,
  signal?: AbortSignal
): Promise<{ deleted: string }> {
  return request<{ deleted: string }>(
    `/admin/providers/${encodeURIComponent(providerId)}`,
    { method: "DELETE", signal }
  )
}

/**
 * 查一次余额。
 *
 * 这是**唯一会现打账单接口**的调用：设置页里点一下才发，页面上不会自动轮询 ——
 * 一次查询最长 8 秒，给它配一个自动触发就是把界面卡在别人的服务上。
 */
export function fetchProviderBalance(
  providerId: string,
  signal?: AbortSignal
): Promise<ProviderBalanceReading> {
  return request<ProviderBalanceReading>(
    `/admin/providers/${encodeURIComponent(providerId)}/balance`,
    { signal }
  )
}

/** 余额概览：只读本地快照（`data/balance.sqlite3`），不打外部接口。 */
export function fetchBalanceOverview(
  signal?: AbortSignal
): Promise<BalanceOverview> {
  return request<BalanceOverview>("/admin/balance", { signal })
}

/**
 * 让后端拿已保存的密钥去问一次上游 `GET {base_url}/models`。
 *
 * 是 POST 不是 GET：它对外部世界有副作用（消耗一次上游配额），响应也不该被缓存。
 */
export function discoverProviderModels(
  providerId: string,
  signal?: AbortSignal
): Promise<DiscoverModelsResponse> {
  return request<DiscoverModelsResponse>(
    `/admin/providers/${encodeURIComponent(providerId)}/models:discover`,
    { method: "POST", signal }
  )
}

/**
 * 草稿态发现：拿**表单里还没保存**的地址与密钥去问一次 `/models`。
 *
 * 为什么需要它：填完地址点「获取可用模型」时 provider 还不存在，走不了
 * `/admin/providers/{id}/models:discover`。这个端点只把参数用于这一次请求，
 * **不落盘、不进日志**，密钥用完即弃。
 *
 * 同样是 POST：对外部世界有副作用、响应不该被缓存（与上面的理由一致）。
 */
export type DraftDiscoverInput = {
  base_url: string
  protocol: string
  api_key?: string
}

export function discoverDraftProviderModels(
  input: DraftDiscoverInput,
  signal?: AbortSignal
): Promise<DiscoverModelsResponse> {
  return request<DiscoverModelsResponse>("/admin/providers/models:discover", {
    method: "POST",
    body: input,
    signal,
  })
}

// ---------------------------------------------------------------------------
// 设置 · 向量与精排（运行期可改，落 data/rag.json）
// ---------------------------------------------------------------------------

/**
 * 库里的向量和当前配置对不对得上。
 *
 * `unknown` 不是「一致」也不是「不一致」，而是**没连数据库、核对不了**：
 * 没有 postgres 时界面必须说「无法核对」，而不是默认显示绿色。
 */
export type RagIndexState = "fresh" | "stale" | "unknown"

export type RagIndexStatus = {
  state: RagIndexState
  /** 库里出现过的 embedding 模型名（去重）。`stale` 时至少两个。 */
  models: string[]
  /** 已入库文档数；`unknown` 时是 0（没有意义，别显示）。 */
  documents: number
}

export type RagEmbeddingProvider = "api" | "local" | "hash"
export type RagRerankProvider = "api" | "local"

export type RagSettingsResponse = {
  embedding_provider: RagEmbeddingProvider
  /** 真正会被调用的那个模型名（走 embedder 对象，不是 `.env` 里那个可能没用上的字段）。 */
  embedding_model: string
  dim: number
  rerank_provider: RagRerankProvider
  rerank_model: string
  rerank_candidates: number
  rerank_enabled: boolean
  /** 被 `data/rag.json` 覆盖的字段名；空数组 = 全部来自 `.env`。 */
  overridden: string[]
  index: RagIndexStatus
}

/**
 * PUT 的语义：字段缺省（`undefined`）表示不改；传 `null` 表示**清掉这条覆盖**、
 * 回落到 `.env`。两者必须分开，否则「我只想改 rerank，结果把 embedding 也重写了」。
 */
export type RagSettingsInput = Partial<{
  embedding_provider: RagEmbeddingProvider
  embedding_model: string | null
  rerank_provider: RagRerankProvider
  rerank_model: string | null
  rerank_candidates: number
  rerank_enabled: boolean
}>

export function fetchRagSettings(
  signal?: AbortSignal
): Promise<RagSettingsResponse> {
  return request<RagSettingsResponse>("/admin/settings/rag", { signal })
}

export function saveRagSettings(
  input: RagSettingsInput,
  signal?: AbortSignal
): Promise<RagSettingsResponse> {
  return request<RagSettingsResponse>("/admin/settings/rag", {
    method: "PUT",
    body: input,
    signal,
  })
}

/** 清掉全部覆盖、整份回落到 `.env`。与工作目录「清空单独一个动作」同一套理由。 */
export function clearRagSettings(
  signal?: AbortSignal
): Promise<RagSettingsResponse> {
  return request<RagSettingsResponse>("/admin/settings/rag", {
    method: "DELETE",
    signal,
  })
}

/**
 * 问一次「这个后端现在有哪些模型」。POST 的理由同上。
 *
 * 注意它列的是**该服务上跑着的全部模型**，不区分 embedding / reranker / chat
 * —— LM Studio 的 `/v1/models` 没有类型字段，界面只能让用户自己挑。
 */
export function discoverRagModels(
  provider: RagEmbeddingProvider | RagRerankProvider,
  signal?: AbortSignal
): Promise<DiscoverModelsResponse> {
  return request<DiscoverModelsResponse>("/admin/settings/rag/models:discover", {
    method: "POST",
    body: { provider },
    signal,
  })
}

// ---------------------------------------------------------------------------
// 设置 · 工作目录（W8-B2）
// ---------------------------------------------------------------------------

/**
 * 工作目录的三个状态。
 *
 * `missing` 与 `unset` **必须分开**：前者是「你配过 X，它现在不在了」，后者是
 * 「你没配过」。合并成一个"没设置"会让用户以为配置丢了、重配一遍，然后完全
 * 想不通为什么模型还是读不到文件。
 */
export type WorkingDirectoryState = "unset" | "ok" | "missing"

export type WorkingDirectoryResponse = {
  /** 配过的绝对路径；`state === "unset"` 时为 null。 */
  working_directory: string | null
  state: WorkingDirectoryState
  /**
   * 设置文件本身的问题（被手改成非法 JSON、读不了等）。只在 GET 里可能出现：
   * 写入路径成功之后不会有问题。
   */
  problem: string | null
}

/** 读当前设置。设置抽屉打开时调一次。 */
export function fetchWorkingDirectory(
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings", { signal })
}

/**
 * 保存工作目录。后端会校验「绝对路径 + 目录已存在」，不合规回 422/404。
 *
 * 响应体就是最新的完整状态，所以调用处直接拿它覆盖本地 state，不用再补一次 GET。
 */
export function setWorkingDirectory(
  path: string,
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings/working-directory", {
    method: "PUT",
    body: { path },
    signal,
  })
}

/**
 * 清空工作目录。**单独一个 DELETE**，不是 `PUT {path: null}`。
 *
 * 后端的理由是「输入框清空后误点保存不能把配置抹掉」；前端这边还要多一层：
 * 界面上必须有一个明确的「取消设置」按钮，否则用户永远猜不到怎么清空。
 */
export function clearWorkingDirectory(
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings/working-directory", {
    method: "DELETE",
    signal,
  })
}

/**
 * 新建一个工作区（建在服务端数据目录的 `workspaces/` 下）并切过去。
 *
 * 响应直接就是新状态，所以调用方拿到之后不需要再 GET 一次。
 */
/**
 * 答复一个写操作的审批请求。
 *
 * 返回 `{applied}`：`false` 表示这张单子已经不在登记处了（用户双击、
 * 或 120 秒已过）。**这不算错误** —— 后端刻意返回 200 而不是 404，
 * 因为"我点了，它生效了"就是用户对这件事的全部认知，弹个错只会让他
 * 以为自己点错、再点一次。所以这里也不抛异常，只在返回值里说。
 */
export function respondToApproval(
  approvalId: string,
  decision: "allowed-once" | "rejected",
  signal?: AbortSignal
): Promise<{ applied: boolean; approval_id: string }> {
  return request<{ applied: boolean; approval_id: string }>(
    `/v1/agent/approvals/${encodeURIComponent(approvalId)}`,
    { method: "POST", body: { decision }, signal }
  )
}

/**
 * 设置 · MCP 服务器（W8-F2）。
 *
 * 密钥与 provider 同一条底线：后端 GET 只回 `env_keys` 与 `env_hints`（末四位），
 * 所以这里也没有「查看密钥」——想换就整把重填，想清空要显式传 `env: {}`。
 *
 * `config_path` 是给「不想用界面、想直接改文件」的用户用的：界面上要把它显示
 * 出来，否则用户只能去翻文档猜 `data/mcp-servers.json` 在哪。
 */
export type McpTransport = "stdio" | "http"
export type McpKind = "read" | "write" | "dangerous"

/**
 * 运行时状态：这一台最近一次连接的结果。应用没走 lifespan 时为 null。
 *
 * 注意字段名是 `id`（与 `McpServerPublic.id` 一致），不是 `server_id` ——
 * 后者是后端 dataclass 的字段名，`to_public()` 输出的是 `id`。这里照着
 * **线上 JSON** 写，否则界面上永远是 `undefined`，而且不会报错。
 *
 * `error` / `detail` 是**可选**的：后端在它们为空串时整个键都不发。
 */
export type McpServerDiagnostic = {
  id: string
  label: string
  connected: boolean
  tool_count: number
  error?: string
  detail?: string
}

/** 公共形态：没有明文 env，只有键名与末四位提示。 */
export type McpServerPublic = {
  id: string
  label: string
  transport: McpTransport
  command: string
  args: string[]
  env_keys: string[]
  env_hints: Record<string, string>
  has_env: boolean
  url: string
  enabled: boolean
  kind: McpKind
  timeout_s: number
  created_at: number
  diagnostic: McpServerDiagnostic | null
}

export type McpServerListResponse = {
  servers: McpServerPublic[]
  /** 整文件级的问题（json 坏了、某条记录不合法），不属于任何一台。 */
  problems: string[]
  transports: McpTransport[]
  kinds: McpKind[]
  max_servers: number
  default_timeout_s: number
  config_path: string
}

/** 新建 / 修改的请求体。`env` 在 PATCH 里是三态，见 `updateMcpServer`。 */
export type McpServerInput = {
  id?: string
  label?: string
  transport?: McpTransport
  command?: string
  args?: string[]
  env?: Record<string, string>
  url?: string
  enabled?: boolean
  kind?: McpKind
  timeout_s?: number | null
}

export type McpProbeResponse = {
  ok: boolean
  tools: string[]
  error: string | null
  detail: string | null
}

export function fetchMcpServers(
  signal?: AbortSignal
): Promise<McpServerListResponse> {
  return request<McpServerListResponse>("/admin/mcp-servers", { signal })
}

export function createMcpServer(
  input: McpServerInput & { id: string },
  signal?: AbortSignal
): Promise<{ server: McpServerPublic; reload_error: string | null }> {
  return request("/admin/mcp-servers", { method: "POST", body: input, signal })
}

/**
 * 修改一台服务器。
 *
 * `env` 的三态是刻意的：不传 = 别动我的密钥；传 `{}` = 清空；传字典 = 整体替换。
 * 没有「只改其中一个键」——那要求后端先把明文回传，与"密钥只写不读"直接冲突。
 */
export function updateMcpServer(
  serverId: string,
  input: McpServerInput,
  signal?: AbortSignal
): Promise<{ server: McpServerPublic; reload_error: string | null }> {
  return request(`/admin/mcp-servers/${encodeURIComponent(serverId)}`, {
    method: "PATCH",
    body: input,
    signal,
  })
}

export function deleteMcpServer(
  serverId: string,
  signal?: AbortSignal
): Promise<{ deleted: string; reload_error: string | null }> {
  return request(`/admin/mcp-servers/${encodeURIComponent(serverId)}`, {
    method: "DELETE",
    signal,
  })
}

/**
 * 试连一次，把发现到的远端工具名报回来。
 *
 * **POST 不是 GET**：它真会拉起一个 node 子进程（stdio）或做一次 HTTP 握手，
 * 有外部副作用，也不该被任何中间层缓存重放。最长可能等 30 秒，所以按钮上
 * 要显示"正在连接"。
 */
export function probeMcpServer(
  serverId: string,
  signal?: AbortSignal
): Promise<McpProbeResponse> {
  return request<McpProbeResponse>(
    `/admin/mcp-servers/${encodeURIComponent(serverId)}/probe`,
    { method: "POST", signal }
  )
}

export function createWorkspace(
  name: string,
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings/workspaces", {
    method: "POST",
    body: { name },
    signal,
  })
}

/**
 * 让服务端弹一个系统原生的「选择文件夹」对话框。
 *
 * 返回 `null` 表示用户取消了 —— 这与"出错"必须分开：取消时什么都不能动，
 * 出错时要让用户看到原因。这个请求会一直挂到用户关掉对话框（服务端上限
 * 600 秒），所以**不要给它设前端超时**（本仓的 `request` 本来也没有超时）。
 */
export function pickWorkingDirectory(
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse | null> {
  return request<WorkingDirectoryResponse | null>(
    "/admin/settings/working-directory/pick",
    { method: "POST", signal }
  )
}

type ChatRequest = {
  messages: ChatMessage[]
  model?: string | null
  temperature?: number
  max_tokens?: number | null
  /**
   * 前几轮被压缩掉的早期历史留下的摘要，`null` = 这一段还没有摘要。
   *
   * 每轮只发「摘要 + 还没被压缩的那部分」：把已经压成摘要的原文
   * 再发一遍，等于压缩白做（既费 token 又让下一轮又超窗）。
   */
  context_summary?: string | null
  /**
   * 要不要让模型先思考（只对推理模型有意义）。
   *
   * `false` = 请上游别思考：首字快 0.5–1.5 秒、少几十上百 token；
   * 省略（或不传）= 不表态，与加这个字段之前完全一致。
   * 上游不认这个参数时会自动退回「不关」，请求不会因此失败。
   */
  thinking?: boolean | null
}

// ---------------------------------------------------------------------------
// 对话多会话（W6.5 补 3）
// ---------------------------------------------------------------------------

/**
 * 列表里的一行。
 *
 * `preview` 是最后一条消息的前 80 字：侧栏要显示「这通对话说到哪了」，
 * 但为了 80 个字去为每一行单独拉一次全文，会把「打开侧栏」变成 N 次请求。
 */
export type ConversationSummary = {
  id: string
  title: string
  model: string | null
  message_count: number
  preview: string
  created_at: string
  updated_at: string
}

export type ConversationList = {
  conversations: ConversationSummary[]
}

export type ConversationMessage = {
  id: number
  role: "user" | "assistant"
  content: string
  meta: Record<string, unknown> | null
}

export type ConversationDetail = {
  id: string
  title: string
  model: string | null
  created_at: string
  updated_at: string
  messages: ConversationMessage[]
}

export type ConversationSaveInput = {
  title: string
  model: string | null
  messages: {
    role: "user" | "assistant"
    content: string
    meta: Record<string, unknown> | null
  }[]
}

/** 列表。`limit` 由后端夹在 [1, 500]。 */
export function fetchConversations(
  signal?: AbortSignal
): Promise<ConversationList> {
  return request<ConversationList>("/v1/chat/conversations", { signal })
}

export function fetchConversation(
  conversationId: string,
  signal?: AbortSignal
): Promise<ConversationDetail> {
  return request<ConversationDetail>(
    `/v1/chat/conversations/${encodeURIComponent(conversationId)}`,
    { signal }
  )
}

/**
 * 全量覆盖保存。同一个 id 重复调用就是覆盖，所以重试用不着额外去重。
 *
 * id 由调用方生成（`crypto.randomUUID()`），不是服务端分配 —— 见后端
 * `chat_routes.py` 的头注释：否则「先聊两句再保存」就得多一次往返。
 */
export function saveConversation(
  conversationId: string,
  payload: ConversationSaveInput,
  signal?: AbortSignal
): Promise<ConversationSummary> {
  return request<ConversationSummary>(
    `/v1/chat/conversations/${encodeURIComponent(conversationId)}`,
    { method: "PUT", body: payload, signal }
  )
}

export function renameConversation(
  conversationId: string,
  title: string,
  signal?: AbortSignal
): Promise<ConversationSummary> {
  return request<ConversationSummary>(
    `/v1/chat/conversations/${encodeURIComponent(conversationId)}`,
    { method: "PATCH", body: { title }, signal }
  )
}

export function deleteConversation(
  conversationId: string,
  signal?: AbortSignal
): Promise<{ deleted: string }> {
  return request<{ deleted: string }>(
    `/v1/chat/conversations/${encodeURIComponent(conversationId)}`,
    { method: "DELETE", signal }
  )
}

/** 非流式对话。 */
export function chatCompletion(
  payload: ChatRequest,
  signal?: AbortSignal
): Promise<ChatCompletionResponse> {
  return request<ChatCompletionResponse>("/v1/chat/completions", {
    method: "POST",
    body: { ...payload, stream: false },
    signal,
  })
}

type ExtractRequest = {
  text: string
  schema: Record<string, unknown>
  temperature?: number
  max_tokens?: number | null
}

/**
 * 结构化抽取。
 *
 * 请求字段名是 `schema`（后端同时接受 `json_schema`，但 OpenAPI 文档里
 * 写的是 `schema`），所以这里用 `schema`，不要"顺手"改成 jsonSchema。
 */
export function extract(
  payload: ExtractRequest,
  signal?: AbortSignal
): Promise<ExtractionResponse> {
  return request<ExtractionResponse>("/v1/extract", {
    method: "POST",
    body: payload,
    signal,
  })
}

/**
 * 上传文档（multipart）。
 *
 * 不手动设 `Content-Type`：浏览器必须自己补上带 `boundary=` 的那个值，
 * 手写成 `multipart/form-data` 会丢掉 boundary，后端解析直接失败。
 */
export async function uploadDocument(
  file: File,
  signal?: AbortSignal
): Promise<DocumentOut> {
  const form = new FormData()
  form.append("file", file)

  let response: Response
  try {
    response = await fetch("/v1/documents", {
      method: "POST",
      headers: { ...authHeaders() },
      body: form,
      signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "请求已取消")
    }
    throw new ApiError("network_error", "无法连接到后端服务")
  }

  // 201 = 新建，200 = 已存在（后端用状态码区分，body 里也有 created 布尔值）。
  if (!response.ok) {
    throw await toApiError(response)
  }

  return (await response.json()) as DocumentOut
}

/**
 * 知识库文档列表。
 *
 * 后端按 `created_at` 倒序返回，前端不再排序：排序规则属于「这批数据怎么组织」，
 * 放在服务端改一次就全端一致，放前端就得每个调用点各写一遍。
 */
export function listDocuments(signal?: AbortSignal): Promise<DocumentList> {
  return request<DocumentList>("/v1/documents", { signal })
}

/**
 * 删除文档。
 *
 * **只删库里的记录，磁盘上的原文件保留** —— 这是刻意的语义（见后端
 * `DocumentDeleted` 的 docstring）：删除的意思是「让它不再被检索到」，
 * 不是「销毁原件」。所以这个函数不需要任何 `deleteFile` 之类的参数。
 */
export function deleteDocument(
  documentId: string,
  signal?: AbortSignal
): Promise<DocumentDeleted> {
  return request<DocumentDeleted>(
    `/v1/documents/${encodeURIComponent(documentId)}`,
    { method: "DELETE", signal }
  )
}

type SearchRequest = {
  q: string
  top_k?: number
  mode?: SearchMode
  rerank?: boolean
  rrf_k?: number
  candidates?: number
  bm25_k1?: number
  bm25_b?: number
}

export function search(
  payload: SearchRequest,
  signal?: AbortSignal
): Promise<SearchResponse> {
  return request<SearchResponse>("/v1/search", {
    query: payload,
    signal,
  })
}

type AskRequest = {
  question: string
  top_k?: number | null
  /** 检索模式。后端默认 hybrid；显式传上来才能在页面上做"同一问题换模式"的对照。 */
  mode?: SearchMode
  rerank?: boolean
  session_id?: string | null
  /**
   * 生成段用的模型（`provider/name` 全名）；不传用默认部署。
   *
   * 只影响**生成**：检索用的 embedding 模型不能按请求切换，库里的向量是入库时
   * 那个模型算的，请求时换模型只会得到噪声排序（见 `GET /v1/index-info`）。
   */
  model?: string | null
}

export function ask(
  payload: AskRequest,
  signal?: AbortSignal
): Promise<AskResponse> {
  return request<AskResponse>("/v1/ask", {
    method: "POST",
    body: payload,
    signal,
  })
}

// ---------------------------------------------------------------------------
// SSE 流式对话
// ---------------------------------------------------------------------------

type StreamChatOptions = ChatRequest & {
  signal?: AbortSignal
  /**
   * 流刚开始、第一帧之前回调一次，带上后端回传的 `X-Request-ID`。
   * 流式响应体里没有 `id` 字段（只有 chunk 的 id），要拿请求号只能读响应头；
   * 这个号是唯一能把界面上的这次调用和日志里那两行记录对上的东西。
   */
  onStart?: (requestId: string | null) => void
  /** 每收到一段增量正文回调一次。 */
  onDelta: (text: string) => void
  /**
   * 推理模型的思考过程（`delta.reasoning_content`）。**不是正文**，不要拼进
   * 回答里；只在正文还没到达的那几秒给界面一点东西可显示。
   *
   * 推理模型从请求发出到吐出第一个正文字要 0.8–2.0 秒，这期间如果不显示
   * 思考内容，界面就是一片空白 —— 用户会觉得"卡住了"。
   */
  onReasoning?: (text: string) => void
  /**
   * 实际服务的模型名（后端每个 chunk 的 `model` 字段，已去掉 provider 前缀）。
   * 只回调一次 —— 同一个流里每个 chunk 的 model 都一样。
   */
  onModel?: (model: string) => void
  /**
   * 收尾帧带回的真实用量（token 与成本）。后端若拿不到上游用量就不会回调，
   * 所以这里可能一次都不触发 —— 不要用「有没有回调」判断请求成败。
   */
  onUsage?: (usage: Usage) => void
  /**
   * 早期历史被压成摘要时回调一次。**在正文帧之前**到达，
   * 即使不接它也不会报错 —— 但下一轮就不知道自己应该发摘要而不是原文。
   */
  onCompacted?: (event: AgentContextCompacted) => void
  /** 流结束时拿到完整文本与耗时信息。 */
  onDone?: (fullText: string) => void
}

/**
 * 手写 SSE 解析的公共部分：`/v1/chat/completions` 与 `/v1/agent/chat` 共用。
 *
 * 为什么抽成一层而不是各写一份：SSE 的坑全在**边界**上 —— 帧分隔符被
 * `read()` 从中间切断、心跳注释行、`[DONE]`、错误体混在正常帧里。两份实现
 * 迟早会在其中一条上改对、另一条留旧 bug，而症状是「以为在流式输出、其实
 * 少了几帧」这种最难查的静默错误。窄接口只留一件事：`onFrame(frame)`。
 *
 * 协议细节（都是后端 `sse.py` / `agent_routes.py` 的真实行为，别凭印象改）：
 * - 每帧 `data: <json>\n\n`，空行是帧结束符；
 * - 每隔 15s 有 `: ping\n\n` 心跳**注释行**，必须以 `:` 开头跳过，
 *   否则 `JSON.parse("ping")` 会抛错；
 * - 正常结束是 `data: [DONE]\n\n`；
 * - 出错时 HTTP 状态码早就发出去了，改不了，所以错误以
 *   `data: {"error":{...}}` 的形式出现在流里——这是唯一能报错的方式。
 */
async function runSse(
  endpoint: string,
  payload: Record<string, unknown>,
  options: {
    signal?: AbortSignal
    onStart?: (requestId: string | null) => void
    /** 每个 `data:` 帧解析成功后回调。`[DONE]` 与错误体不会传进来。 */
    onFrame: (frame: Record<string, unknown>) => void
  }
): Promise<void> {
  const { onStart, onFrame, signal } = options

  let response: Response
  try {
    response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ ...payload, stream: true }),
      signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "请求已取消")
    }
    throw new ApiError("network_error", "无法连接到后端服务")
  }

  // 鉴权、参数校验这些错误发生在流开始之前，仍然是正常 HTTP 错误。
  if (!response.ok) {
    throw await toApiError(response)
  }
  if (!response.body) {
    throw new ApiError("internal_error", "响应没有可读的流")
  }

  // 请求号在响应头里 —— 流式响应的 body 全是 chunk，没有别的地方能拿到它。
  onStart?.(response.headers.get("X-Request-ID"))

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  let streamError: ApiError | null = null

  const handleFrame = (rawFrame: string): boolean => {
    // 一帧可能包含多行，但后端只发一行 `data: ...`；保留多行拼接逻辑更稳。
    const dataLines: string[] = []
    for (const line of rawFrame.split("\n")) {
      // 以 `:` 开头是 SSE 注释（心跳），必须跳过。
      if (line.startsWith(":")) {
        continue
      }
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart())
      }
    }
    if (dataLines.length === 0) {
      return false
    }

    const data = dataLines.join("\n")
    if (data === "[DONE]") {
      return true
    }

    let parsed: unknown
    try {
      parsed = JSON.parse(data)
    } catch {
      // 单帧 JSON 坏了不该中断整个流，跳过继续读下一帧。
      return false
    }

    if (isErrorBody(parsed)) {
      const body = parsed.error
      streamError = new ApiError(
        (body.code as ErrorCode) ?? "internal_error",
        body.message ?? "流式响应中断",
        { requestId: body.request_id ?? null, detail: body.detail }
      )
      return true
    }

    if (typeof parsed === "object" && parsed !== null) {
      onFrame(parsed as Record<string, unknown>)
    }
    return false
  }

  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) {
        break
      }
      buffer += decoder.decode(value, { stream: true })

      // SSE 用空行分隔帧，这里按空行切，最后一段留到下一轮补数据。
      let boundary = buffer.indexOf("\n\n")
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        if (handleFrame(frame)) {
          if (streamError) {
            throw streamError
          }
          return
        }
        boundary = buffer.indexOf("\n\n")
      }
    }

    // 流自然结束但没收到 [DONE]：把残留的最后一帧处理掉。
    if (buffer.trim().length > 0) {
      handleFrame(buffer)
    }
  } catch (error) {
    if (error instanceof ApiError) {
      throw error
    }
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "请求已取消")
    }
    throw new ApiError("network_error", "流式连接中断")
  } finally {
    // 用户中途取消时也要释放 reader，否则底层连接会一直挂着。
    reader.releaseLock()
  }

  if (streamError) {
    throw streamError
  }
}

/**
 * 流式对话（纯文本，不带工具）。
 *
 * 只认 OpenAI 协议：正文在 `choices[0].delta.content`，用量在收尾帧的
 * `usage`。`/v1/agent/chat` 也发同样的正文帧，所以这两个端点对「只看文字」
 * 的客户端是可互换的 —— 那是 agent 端点的降级兼容，不是巧合。
 */
export async function streamChat(options: StreamChatOptions): Promise<string> {
  const {
    onStart,
    onDelta,
    onReasoning,
    onModel,
    onUsage,
    onCompacted,
    onDone,
    signal,
    ...payload
  } = options

  let fullText = ""
  let modelReported = false

  await runSse("/v1/chat/completions", payload, {
    signal,
    onStart,
    onFrame: (frame) => {
      // 压缩帧和 OpenAI 的 chunk 完全不是一个形状（它没有 `choices`），
      // **必须在读 `chunk` 字段之前分派掉**：否则它会被当成一个空正文帧
      // 静默丢掉，摘要留不下来，下一轮又开始超窗。
      if (frame.type === "context_compacted") {
        onCompacted?.(readCompacted(frame))
        return
      }
      const chunk = frame as ChatCompletionChunk
      // 模型名只在第一个 chunk 报一次；后面对比没意义，不必回调多次。
      if (!modelReported && typeof chunk.model === "string" && chunk.model.length > 0) {
        modelReported = true
        onModel?.(chunk.model)
      }
      // 收尾帧只带 usage、`choices` 是空数组，先取用量再取文本。
      if (chunk.usage) {
        onUsage?.(chunk.usage)
      }
      // 思考帧与正文帧可能同帧到达（上游偶尔这样），两个分支都要走一遍。
      const reasoning = chunk.choices?.[0]?.delta?.reasoning_content
      if (typeof reasoning === "string" && reasoning.length > 0) {
        onReasoning?.(reasoning)
      }
      const text = chunk.choices?.[0]?.delta?.content
      if (typeof text === "string" && text.length > 0) {
        fullText += text
        onDelta(text)
      }
    },
  })

  onDone?.(fullText)
  return fullText
}

// ---------------------------------------------------------------------------
// Agent 流式对话（带工具轨迹帧）
// ---------------------------------------------------------------------------

/**
 * 一次工具调用。字段语义对齐 AG-UI 的 `ToolCallStart`（`toolCallId` /
 * `toolCallName`），但保持后端的 snake_case —— 中间多一层驼峰转换只会让
 * 「帧里是什么」和「代码里叫什么」对不上，排查时得两边翻。
 */
export type AgentToolCall = {
  step: number
  toolCallId: string
  toolName: string
  /** 模型给的原始 JSON 字符串。**不在这一层解析** —— 展示的是模型的原话。 */
  arguments: string
}

/**
 * 一次写操作在等用户批准。
 *
 * 帧里**没有工具参数副本**：参数已经在前面那条 `tool_call` 帧里给过了，
 * 再带一份只会有两个版本对不上的风险（后端 `_approval_frame` 的 docstring
 * 写了同一件事）。界面要展示参数就从 `toolCallId` 去找那条 `tool_call`。
 */
export type AgentApprovalRequest = {
  step: number
  /** 这条审批单的 id。答复它时要原样回传。 */
  approvalId: string
  /** 对应哪一次工具调用。用来把审批和已经出现的工具卡片连起来。 */
  toolCallId: string
  toolName: string
  /** 参数的简短预览（后端截到 400 字）。只用于日志式的摘要展示。 */
  preview: string
}

/**
 * 审批的结局。前两个是**用户**给的，后三个是**服务端**产生的。
 *
 * 界面必须把它们分开说：`rejected` 是"你不让"，`unavailable` 是"没人答复"，
 * `cancelled` 是"会话断了"。混成一句"操作失败"，用户会以为工具自己坏了，
 * 然后反复重试一个永远不会通过的操作。
 */
export type AgentApprovalOutcome =
  | "allowed-once"
  | "rejected"
  | "cancelled"
  | "unavailable"

/** 一次工具执行结果。`blocked` 是护栏拦下的重复调用，不是失败。 */
export type AgentToolResult = {
  step: number
  toolCallId: string
  toolName: string
  ok: boolean
  blocked: boolean
  content: string
  error: string | null
  durationMs: number
  /**
   * 这次调用的审批结局。`null`/缺省表示"这次调用不需要审批"（读工具）。
   *
   * 必须和 `ok` 分开：`ok === false` 有六七种原因（审批被拒、参数错误、
   * 路径越界、超时……），其中只有审批那几种是用户自己做的决定。混在一起
   * 显示成"失败"，用户会以为是自己没填对参数。
   */
  approval: AgentApprovalOutcome | null
  /**
   * 这次调用带回来的待办清单（`data.todos`）。只有 `todo_write` 会有。
   *
   * 空数组 = 这次没给清单，和"给了但内容是空"是一回事（`todo_write` 传空
   * 数组就是清空），两者在界面上都不该有别。
   */
  todos: AgentTodoItem[]
}

/**
 * 待办清单里的一项。
 *
 * 形状由后端 `src/lab/agent/todo.py` 定：**没有 id**，因为整份清单是替换式
 * 更新（last-write-wins），条目不需要稳定身份；`content` 在同一份清单里
 * 唯一，前端就靠它当 React key。
 */
export type AgentTodoStatus = "pending" | "in_progress" | "completed"

export type AgentTodoItem = {
  content: string
  status: AgentTodoStatus
}

/** 护栏为什么停下。`final` 之外的两个都意味着答案是被截断的。 */
export type AgentStopReason = "final" | "max_steps" | "token_budget"

/**
 * 一次上下文压缩的结果：早期若干条消息被换成了 `summary` 这一条。
 *
 * 单独一个类型而不是塞进 `AgentFinished`：压缩发生在**流中途**（可能不止一次），
 * 而结束帧只描述整轮结局；非流式响应体里的 `compaction` 是同一个形状，
 * 两条路径共用它才不会各写一份「摘要 + dropped + kept」。
 */
export type ContextCompaction = {
  /** 被压掉的那段历史浓缩成的摘要，下一轮请求原样带回（`context_summary`）。 */
  summary: string
  /** 被换掉的原文条数。界面上的压缩角标按它累加。 */
  dropped: number
  /** 压缩后留下的条数（含那条摘要消息）。 */
  kept: number
}

/**
 * 流式 `context_compacted` 帧。
 *
 * `reason` 是 `string` 而不是字面量 `"overflow"`：前端不对它分支、只展示，
 * 写死字面量等于让后端日后多一个原因就静默丢掉整整一帧。
 */
export type AgentContextCompacted = ContextCompaction & {
  /** 压下去的原因。目前只有 `overflow`（撞了上下文窗口）。 */
  reason: string
}

/**
 * 流式 `thinking` 帧：一步之前的思考链（推理模型才有）。
 *
 * 它**不是一步**：界面把它插在工具调用之间显示，步数计数器不认它。
 * 整段一次到（后端决策轮是非流式的），没有增量。
 */
export type AgentThinking = {
  /** 这段思考属于第几步（用它把文字插到那一步上方）。 */
  step: number
  text: string
}

export type AgentFinished = {
  stopReason: AgentStopReason
  totalTokens: number
  totalCostUsd: number
}

type StreamAgentOptions = ChatRequest & {
  signal?: AbortSignal
  onStart?: (requestId: string | null) => void
  onDelta: (text: string) => void
  onModel?: (model: string) => void
  onUsage?: (usage: Usage) => void
  onThinking?: (event: AgentThinking) => void
  onToolCall?: (event: AgentToolCall) => void
  onToolResult?: (event: AgentToolResult) => void
  onApprovalRequest?: (event: AgentApprovalRequest) => void
  /**
   * 上下文被压缩一段时回调。**在正文帧之前**到达，一整轮可能不止一次。
   */
  onCompacted?: (event: AgentContextCompacted) => void
  onFinished?: (event: AgentFinished) => void
}

function readString(record: Record<string, unknown>, key: string): string {
  const value = record[key]
  return typeof value === "string" ? value : ""
}

function readNumber(record: Record<string, unknown>, key: string): number {
  const value = record[key]
  return typeof value === "number" && Number.isFinite(value) ? value : 0
}

function readThinking(record: Record<string, unknown>): AgentThinking {
  return {
    step: readNumber(record, "step"),
    text: readString(record, "text"),
  }
}

function readToolCall(record: Record<string, unknown>): AgentToolCall {
  return {
    step: readNumber(record, "step"),
    toolCallId: readString(record, "tool_call_id"),
    toolName: readString(record, "tool_name"),
    arguments: readString(record, "arguments"),
  }
}

/**
 * 帧里的 `data` 对象。不是对象一律当没有。
 *
 * `data` 是**不发给模型**的结构化附带信息（见 `ToolResult.data`），前端不
 * 解析同一件事的中文正文，读的是这里。少一份不该让整条结果读不出来。
 */
function readToolData(raw: unknown): Record<string, unknown> | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null
  }
  return raw as Record<string, unknown>
}

const TODO_STATUSES: readonly AgentTodoStatus[] = [
  "pending",
  "in_progress",
  "completed",
]

/**
 * 待办清单的白名单读取。
 *
 * 导出给 `chat-session.ts` 复用：同一个形状有**两条**进入路径（SSE 帧、
 * 库里读出来的 `meta`），各写一份校验迟早会漂 —— 一边认 `in_progress`
 * 另一边认 `in-progress`，症状是刷新前后同一个条目的状态点颜色不一样。
 */
export function readTodos(raw: unknown): AgentTodoItem[] {
  if (!Array.isArray(raw)) {
    return []
  }
  const items: AgentTodoItem[] = []
  for (const entry of raw) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      continue
    }
    const record = entry as Record<string, unknown>
    const content = readString(record, "content").trim()
    const status = TODO_STATUSES.find((item) => item === record.status)
    // 认不出的条目直接丢，不是整份清单丢：丢一条只是少显示一行，
    // 整份丢会让面板在刷新后凭空消失，而用户却记得自己列过清单。
    if (content.length > 0 && status !== undefined) {
      items.push({ content, status })
    }
  }
  return items
}

function readToolResult(record: Record<string, unknown>): AgentToolResult {
  const error = record.error
  return {
    step: readNumber(record, "step"),
    toolCallId: readString(record, "tool_call_id"),
    toolName: readString(record, "tool_name"),
    ok: record.ok === true,
    blocked: record.blocked === true,
    content: readString(record, "content"),
    error: typeof error === "string" ? error : null,
    durationMs: readNumber(record, "duration_ms"),
    approval: readApprovalOutcome(record.approval),
    // `data.todos`：只有 `todo_write` 会给。不给空数组，界面就能用
    // 「长度是否为零」判断这次调用有没有清单，不用再额外看工具名。
    todos: readTodos(readToolData(record.data)?.todos),
  }
}

const APPROVAL_OUTCOMES: readonly AgentApprovalOutcome[] = [
  "allowed-once",
  "rejected",
  "cancelled",
  "unavailable",
]

function readApprovalOutcome(value: unknown): AgentApprovalOutcome | null {
  if (typeof value !== "string") {
    return null
  }
  return APPROVAL_OUTCOMES.find((item) => item === value) ?? null
}

function readApprovalRequest(record: Record<string, unknown>): AgentApprovalRequest {
  return {
    step: readNumber(record, "step"),
    approvalId: readString(record, "approval_id"),
    toolCallId: readString(record, "tool_call_id"),
    toolName: readString(record, "tool_name"),
    preview: readString(record, "preview"),
  }
}

function readFinished(record: Record<string, unknown>): AgentFinished {
  const reason = readString(record, "stop_reason")
  const stopReason: AgentStopReason =
    reason === "max_steps" || reason === "token_budget" ? reason : "final"
  return {
    stopReason,
    totalTokens: readNumber(record, "total_tokens"),
    totalCostUsd: readNumber(record, "total_cost_usd"),
  }
}

/**
 * `context_compacted` 帧 → `AgentContextCompacted`。
 *
 * 用 `readString` / `readNumber` 而不是强转：帧里的字段名是 snake_case 且
 * 由后端厂站定，拿不到就当没有 —— 一个压缩计数对不上不该让整条流断。
 */
function readCompacted(record: Record<string, unknown>): AgentContextCompacted {
  return {
    summary: readString(record, "summary"),
    dropped: readNumber(record, "dropped"),
    kept: readNumber(record, "kept"),
    reason: readString(record, "reason"),
  }
}

/**
 * 流式对话 + 工具调用（`POST /v1/agent/chat`）。
 *
 * 与 `streamChat` 的差别只有一个：这个端点在正文帧之外**多下发几种带
 * `type` 的帧**（`tool_call` / `tool_result` / `approval_request` /
 * `context_compacted` / `agent_finished`），正文仍然走
 * `choices[0].delta.content`。所以分派顺序必须是「先看 type，再看 OpenAI
 * 字段」—— 反过来会把工具帧当成空正文悄悄丢掉，页面看起来一切正常，只是
 * 永远不显示它调了什么。
 *
 * 这也是 `streamChat` 不能直接复用的原因：那边只读 `choices`，未知帧一律
 * 被忽略。而静默丢弃恰恰是这类项目最难发现的一类 bug。
 */
export async function streamAgent(options: StreamAgentOptions): Promise<string> {
  const {
    onStart,
    onDelta,
    onModel,
    onUsage,
    onThinking,
    onToolCall,
    onToolResult,
    onApprovalRequest,
    onCompacted,
    onFinished,
    signal,
    ...payload
  } = options

  let fullText = ""
  let modelReported = false

  await runSse("/v1/agent/chat", payload, {
    signal,
    onStart,
    onFrame: (frame) => {
      const type = typeof frame.type === "string" ? frame.type : ""
      if (type === "thinking") {
        // 必须在 `tool_call` 之前分派：思考帧没有 `choices`，落到兜底
        // 分支就是一个空正文帧 —— 静默丢掉。
        onThinking?.(readThinking(frame))
        return
      }
      if (type === "tool_call") {
        onToolCall?.(readToolCall(frame))
        return
      }
      if (type === "tool_result") {
        onToolResult?.(readToolResult(frame))
        return
      }
      if (type === "approval_request") {
        onApprovalRequest?.(readApprovalRequest(frame))
        return
      }
      if (type === "context_compacted") {
        // **必须在读 `choices` 之前分派**：压缩帧没有 `choices`，落到兜底分支
        // 就是一个空正文帧 —— 静默丢掉。
        onCompacted?.(readCompacted(frame))
        return
      }
      if (type === "agent_finished") {
        onFinished?.(readFinished(frame))
        return
      }
      if (type === "step_started") {
        // 目前界面只按工具调用计步，这一帧不单独渲染。留着分支是为了
        // 让「哪些帧已知」在代码里是显式的，而不是靠兜底吞掉。
        return
      }

      const chunk = frame as ChatCompletionChunk
      if (!modelReported && typeof chunk.model === "string" && chunk.model.length > 0) {
        modelReported = true
        onModel?.(chunk.model)
      }
      if (chunk.usage) {
        onUsage?.(chunk.usage)
      }
      const text = chunk.choices?.[0]?.delta?.content
      if (typeof text === "string" && text.length > 0) {
        fullText += text
        onDelta(text)
      }
    },
  })

  return fullText
}
// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

/** 类型守卫，让页面里能写 `if (error instanceof ApiError)` 之外的分支。 */
export function isAbortError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "aborted"
}

/**
 * 把 JSON 字符串解析成对象，用于"用户手输 JSON Schema"这类输入框。
 * 返回 `{value}` 或 `{error}` 而不是抛异常，方便直接绑到表单错误提示上。
 */
export function parseJsonObject(
  text: string
): { value: Record<string, unknown> } | { error: string } {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch (error) {
    const message = error instanceof Error ? error.message : "无法解析"
    return { error: `JSON 格式错误：${message}` }
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { error: "需要一个 JSON 对象" }
  }
  return { value: parsed as Record<string, unknown> }
}
