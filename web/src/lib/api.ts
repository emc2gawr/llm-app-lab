/**
 * 后端 API 出口层：路径根相对（`/v1/...`，不拼 vite base）、token 只从 localStorage 读、
 * 失败一律归一成 `ApiError`（业务分支看 `code` 不看 HTTP 状态）。
 */

const TOKEN_STORAGE_KEY = "lab.apiToken"

/** 任一受保护请求收到 401 时广播；`request()` 在组件树之外，用事件与令牌门解耦。 */
export const TOKEN_CHALLENGE_EVENT = "lab:token-challenge"

// 类型与后端 Pydantic 模型一一对应：字段名不要改（改了是静默 undefined）。
export type ErrorCode =
  | "invalid_request"
  | "unauthorized"
  | "config_error"
  // 一个 provider 都没配：409 而不是 500，前端应直接把人引到设置页。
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
  // MCP 服务器配置：填错 command/transport 是 422，重名 409，找不到 404。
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
  /** 非流式：这次是否压缩过历史；`null`/缺省 = 没压缩。流式走 `context_compacted` 帧。 */
  compaction?: ContextCompaction | null
}

export type ChatCompletionChunk = {
  id: string
  object: string
  created: number
  model: string
  choices: Array<{
    index: number
    /** 推理模型的思考内容（此时 `content` 为 null），不能拼进正文，否则回答里混进自我嘀咕。 */
    delta: { content?: string | null; reasoning_content?: string | null }
    finish_reason: string | null
  }>
  /** 只有收尾那一帧带（此时 `choices` 是空数组），其余帧为 null。 */
  usage?: Usage | null
}

/** 一条网页搜索结果。`snippet` 是搜索引擎给的摘要，可能为空。 */
export type WebSearchHit = {
  title: string
  url: string
  snippet: string
}

/**
 * 一轮开头的网页搜索。**失败也走这里**（`error` 非空）：搜索失败不该打断回答，
 * 界面要能把「搜了但没搜到」和「没开搜索」分开说。
 */
export type WebSearchReport = {
  /** 搜索走 SearXNG，读取走 web_fetch 抓正文。 */
  action: "search" | "fetch"
  query: string
  results: WebSearchHit[]
  elapsedMs: number
  /** 读取正文时是否被截断；搜索时为 false。 */
  truncated: boolean
  /** 读到的正文字符数；搜索时为 0。 */
  chars: number
  error: string | null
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
 * `GET /v1/documents` 的一行。
 * `display_name` 去掉了内容寻址前缀；`size_bytes` 为 null（原文件已不在磁盘）时显示 `—`。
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
  /** 实际调用的重排模型名（`RERANK_PROVIDER=local` 时是 `local_rerank_model`）；没生效为 null。 */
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
  /** embedding 模型名；`mode=bm25` 时为 null（那次根本没有向量化）。 */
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
  /** 检索段用的 embedding 模型；`mode=bm25` 时为 null。与上面的 `model` 是两个不同的模型。 */
  embedding_model: string | null
  mode: SearchMode
  /** 精排元信息：请求侧的 `rerank` 是开关，这里是 `RerankInfo | null`。 */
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
  /** 成本来源：`price_table` = 价格表里查到，`none` = 没收录；旧后端没有这个字段。 */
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
  /** 成本来源（同 `ModelUsage`）：`none` 时界面写「未收录价格」而不是 `$0.000000`。 */
  cost_source?: "price_table" | "none"
  /** 记账时刻（Unix 秒）；流式记的是收尾时刻，不是首字时刻。 */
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
  /** 落盘历史（SQLite，保留 30 天）的当前页；`recent` 是进程内环形缓冲，口径不同别混用。 */
  events?: UsageEvent[]
  /** 满足筛选条件的历史总条数，用来显示「总计」并判断能不能再往前翻。 */
  history_total?: number
  has_more?: boolean
  /** 下一页的游标（`before_id`）；`has_more` 为 false 时是 null。 */
  next_before_id?: number | null
}

/** 一条落盘记录 = 进程内 `RecentUsage` + 数据库主键；`id` 同时是游标分页的锚点。 */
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
  /** 后端有没有配 `API_TOKEN`；没配时设置里不该出现「访问令牌」一栏（填了也不影响请求）。 */
  auth_required: boolean
}

/**
 * 所有失败的统一形态：`code` 为后端错误码（本地补 `network_error` / `aborted`），
 * `requestId` 用于把问题定位到服务端日志的某一行。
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

  /** 只有 internal_error / config_error 值得给用户看 request_id。 */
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

/** 把失败响应转成 ApiError：先读 body 才能拿到 `code` 与 `request_id`。 */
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

  // 没有结构化错误体 = 请求很可能没到后端（Vite / 反向代理的 HTML 错误页），
  // 502/503/504 按 network_error 处理：归到 internal_error 会被 displayMessage
  // 遮蔽成「服务内部错误，已记录」，把真正原因从界面上抹掉。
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

/** 问答页的模型选择。与对话页分开存：两个页面的模型是两个不同的决定。 */
export const ASK_MODEL_STORAGE_KEY = "lab.askModel"

/** 上次选的模型（本地偏好，不进 usage 账本）；localStorage 抛错时只当本次没选。 */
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

type RequestOptions = {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
  query?: Record<string, string | number | boolean | null | undefined>
  body?: unknown
  signal?: AbortSignal
}

/** 拼查询串；`undefined` / `null` 直接跳过。 */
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
      // 令牌没带或不对：广播出去，控制台的令牌门退回输入状态（一处解决，不逐个 catch）。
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

/** 健康检查。不需要 token——它同时用来判断"后端活没活"和"token 对不对"。 */
export function fetchHealth(signal?: AbortSignal): Promise<HealthPayload> {
  return request<HealthPayload>("/healthz", { signal })
}

/** 网页搜索有没有配好。只回布尔与配置摘要，用来决定开关是否置灰。 */
export type WebStatusPayload = {
  configured: boolean
  base_url: string
  search_limit: number
  fetch_max_chars: number
}

export function fetchWebStatus(signal?: AbortSignal): Promise<WebStatusPayload> {
  return request<WebStatusPayload>("/v1/web/status", { signal })
}

/** Prometheus 文本指标；不走 `request()`，因为返回 `text/plain`，`json()` 会直接炸。 */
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

/** 进程内累计用量与最近调用明细（`recent` 省略时后端默认 20 条）。 */
export function fetchUsage(
  signal?: AbortSignal,
  recent?: number
): Promise<UsageSnapshot> {
  return request<UsageSnapshot>("/admin/usage", { query: { recent }, signal })
}

/** 调用历史（落盘）：传 `recent: 0` 让后端别把进程内那 20 条也塞进来。 */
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

// 审计日志（只读）。

/** 审计统计。闭集（`actions` / `outcomes`）由后端给，界面不硬编码；`counts` 只含非零动作。 */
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

/** 一页审计；`count` 是本页条数不是总数（总数只能由 `AuditStats.counts` 求和）。 */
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
 * provider 的公开形态：**没有 api_key**，`has_key` / `key_hint`（末四位）是只写不读的唯一出口。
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
 * 余额查询配置：`preset` 决定账单接口形状，`per_unit` 做最小单位换算（分 → 美元是 100）。
 * 挂在 provider 上是因为余额是**每把 key** 的属性。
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

/** 索引与精排的当前配置；检索页空状态下也要能回答「向量是谁算的」。 */
export function fetchIndexInfo(signal?: AbortSignal): Promise<IndexInfoResponse> {
  return request<IndexInfoResponse>("/v1/index-info", { signal })
}
export function fetchProviders(
  signal?: AbortSignal
): Promise<ProviderListResponse> {
  return request<ProviderListResponse>("/admin/providers", { signal })
}

/** 调整渠道展示顺序：传整份 id 列表（相对指令在并发写时会互相踩），后端重排后一次写回。 */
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

/** 查一次余额：唯一会现打账单接口的调用，只由用户点击触发（一次最长 8 秒）。 */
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

/** 让后端拿已保存的密钥问一次上游 `GET {base_url}/models`；POST 因为它有外部副作用。 */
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
 * 草稿态发现：拿表单里还没保存的地址与密钥问一次 `/models`，不落盘、不进日志、用完即弃。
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

// 设置 · 向量与精排：运行期可改，落 data/rag.json。

/** 库里的向量与当前配置是否对得上；`unknown` = 没连库、核对不了，不能当一致。 */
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

/** PUT 语义：字段 `undefined` = 不改，`null` = 清掉这条覆盖、回落到 `.env`。 */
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

/** 清掉全部覆盖、整份回落到 `.env`。 */
export function clearRagSettings(
  signal?: AbortSignal
): Promise<RagSettingsResponse> {
  return request<RagSettingsResponse>("/admin/settings/rag", {
    method: "DELETE",
    signal,
  })
}

/** 问后端有哪些模型；本地与云端一起列，同一个名字只出现一次。 */
export function discoverRagModels(
  signal?: AbortSignal
): Promise<DiscoverModelsResponse> {
  return request<DiscoverModelsResponse>("/admin/settings/rag/models:discover", {
    method: "POST",
    body: { provider: "any" },
    signal,
  })
}

/** 重建索引任务的状态（后端后台协程跑，前端轮询）。 */
export type RagReindexState =
  | "idle"
  | "running"
  | "done"
  | "failed"
  | "cancelled"

export type RagReindexStatus = {
  state: RagReindexState
  /** 要重灌的文档总数；`idle` 时为 0。 */
  documents: number
  /** 已处理完的文档数。 */
  done: number
  /** 已重算的切片数 / 涉及切片总数。 */
  embedded: number
  chunks: number
  /** 失败文档：[文件名, 原因]；单篇失败不中断整轮。 */
  failed: [string, string][]
  error: string | null
  cancelling: boolean
  started_at: string | null
  finished_at: string | null
}

export function fetchRagReindex(signal?: AbortSignal): Promise<RagReindexStatus> {
  return request<RagReindexStatus>("/admin/settings/rag/reindex", { signal })
}

/** 启动重灌（202）；已在跑时后端回 409 `reindex_conflict`。 */
export function startRagReindex(
  signal?: AbortSignal
): Promise<RagReindexStatus> {
  return request<RagReindexStatus>("/admin/settings/rag/reindex", {
    method: "POST",
    signal,
  })
}

export function cancelRagReindex(
  signal?: AbortSignal
): Promise<RagReindexStatus> {
  return request<RagReindexStatus>("/admin/settings/rag/reindex/cancel", {
    method: "POST",
    signal,
  })
}

/** `missing`（配过但目录不在了）与 `unset`（没配过）必须分开，合并会让用户以为配置丢了。 */
export type WorkingDirectoryState = "unset" | "ok" | "missing"

export type WorkingDirectoryResponse = {
  /** 配过的绝对路径；`state === "unset"` 时为 null。 */
  working_directory: string | null
  state: WorkingDirectoryState
  /** 设置文件本身的问题（非法 JSON、读不了）；只在 GET 里可能出现。 */
  problem: string | null
}

/** 读当前设置。设置抽屉打开时调一次。 */
export function fetchWorkingDirectory(
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings", { signal })
}

/** 保存工作目录；响应就是最新完整状态，调用处直接拿它覆盖本地 state。 */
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

/** 清空工作目录。单独一个 DELETE，不是 `PUT {path: null}`：输入框清空后误点保存不能抹掉配置。 */
export function clearWorkingDirectory(
  signal?: AbortSignal
): Promise<WorkingDirectoryResponse> {
  return request<WorkingDirectoryResponse>("/admin/settings/working-directory", {
    method: "DELETE",
    signal,
  })
}

/**
 * 答复一个写操作的审批请求。返回 `{applied}`：`false` 表示单子已不在登记处（双击或 120 秒已过），
 * 不算错误、不抛异常（后端刻意回 200 而不是 404）。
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
 * 拉取还在等的审批单（页面刷新后重建卡片用）。字段与 SSE 的 `approval_request` 帧一致。
 */
export function listPendingApprovals(signal?: AbortSignal): Promise<AgentApprovalRequest[]> {
  return request<{ items: Record<string, unknown>[] }>("/v1/agent/approvals", { signal }).then(
    (body) => body.items.map(readApprovalRequest)
  )
}

/** 取消一条还在跑的 Agent run：停模型与工具，订阅端会收到 `run_cancelled` 帧。 */
export async function cancelAgentRun(runId: string, signal?: AbortSignal): Promise<void> {
  await request(`/v1/agent/runs/${encodeURIComponent(runId)}/cancel`, {
    method: "POST",
    signal,
  })
}

/**
 * 设置 · MCP 服务器。密钥与 provider 同一条底线：GET 只回 `env_keys` / `env_hints`（末四位），
 * 想换就整把重填，想清空要显式传 `env: {}`。
 */
export type McpTransport = "stdio" | "http"
export type McpKind = "read" | "write" | "dangerous"

/**
 * 运行时状态：这一台最近一次连接的结果，应用没走 lifespan 时为 null。
 * 字段名照线上 JSON 是 `id`，不是后端 dataclass 的 `server_id`。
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

/** 修改一台服务器。`env` 三态：不传 = 别动密钥，`{}` = 清空，字典 = 整体替换。 */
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

/** 试连一次并报回远端工具名。**POST 不是 GET**：会拉起子进程或做 HTTP 握手，最长等 30 秒。 */
export function probeMcpServer(
  serverId: string,
  signal?: AbortSignal
): Promise<McpProbeResponse> {
  return request<McpProbeResponse>(
    `/admin/mcp-servers/${encodeURIComponent(serverId)}/probe`,
    { method: "POST", signal }
  )
}

/** 新建工作区（建在服务端数据目录的 `workspaces/` 下）并切过去；响应就是新状态。 */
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

/** 让服务端弹系统原生「选择文件夹」。返回 `null` = 用户取消（不是错误）；可能挂到 600 秒，别设前端超时。 */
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
  /** 被压缩掉的早期历史摘要（`null` = 还没有）；每轮只发摘要 + 未压缩部分，别重发原文。 */
  context_summary?: string | null
  /** 是否让模型思考：`false` = 请上游关闭（首字快、省 token）；省略 = 不表态。 */
  thinking?: boolean | null
  /** 先搜网页再回答；后端没配 `WEB_SEARCH_BASE_URL` 时回 409。省略 = 不搜。 */
  web_search?: boolean | null
}

/** 列表里的一行；`preview` 是最后一条消息的前 80 字，避免为每行单独拉全文。 */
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

/** 全量覆盖保存：同一 id 重复调用即覆盖，重试不用去重；id 由调用方生成（`crypto.randomUUID()`）。 */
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

/** 结构化抽取。Web UI 没有页面入口（旧版单页 `/` 仍用它）；请求字段名是 `schema`。 */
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

/** 上传文档（multipart）。不要手设 `Content-Type`：浏览器必须自己补 `boundary=`。 */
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

/** 知识库文档列表；后端按 `created_at` 倒序返回，前端不再排序。 */
export function listDocuments(signal?: AbortSignal): Promise<DocumentList> {
  return request<DocumentList>("/v1/documents", { signal })
}

/** 删除文档：**只删库里的记录，磁盘上的原文件保留**（删除 = 让它不再被检索到）。 */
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
  /** 生成段用的模型（`provider/name`）；只影响生成，检索用的 embedding 不能按请求切换。 */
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

type StreamChatOptions = ChatRequest & {
  signal?: AbortSignal
  /** 流开始、第一帧之前回调一次，带上响应头 `X-Request-ID`（响应体里没有请求号）。 */
  onStart?: (requestId: string | null) => void
  /** 每收到一段增量正文回调一次。 */
  onDelta: (text: string) => void
  /** 推理模型的思考过程，**不是正文**，别拼进回答；只用于首字前的占位显示。 */
  onReasoning?: (text: string) => void
  /** 实际服务的模型名（chunk 的 `model`，已去掉 provider 前缀）；只回调一次。 */
  onModel?: (model: string) => void
  /** 收尾帧带回的用量；后端拿不到上游用量时不会回调，别拿它判断成败。 */
  onUsage?: (usage: Usage) => void
  /** 早期历史被压成摘要时回调一次（在正文帧之前）；不接它下一轮就不知道该发摘要。 */
  onCompacted?: (event: AgentContextCompacted) => void
  /** 开头搜过网页时回调一次（在第一帧之前）：整段搜索结果一次给全，不随正文增量。 */
  onWebSearch?: (report: WebSearchReport) => void
  /** 联网前的思考增量：模型决定要不要搜、搜什么的那段推理。 */
  onWebThink?: (text: string) => void
  /** 流结束时拿到完整文本与耗时信息。 */
  onDone?: (fullText: string) => void
}

/** 断线续传的重试上限与退避基数：网络抖一下不该让整段回答重跑，但无限重试会把界面挂住。 */
const MAX_RESUMES = 3
const RESUME_BACKOFF_MS = 300

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

type RunSseOptions = {
  signal?: AbortSignal
  /** 流开始、第一帧之前回调一次，带响应头 `X-Request-ID`；重连不会重复回调。 */
  onStart?: (requestId: string | null) => void
  /** 每个 `data:` 帧解析成功后回调。`[DONE]` 与错误体不会传进来。 */
  onFrame: (frame: Record<string, unknown>) => void
  /** 响应头带 `X-Run-Id` 时回调一次：它既是续传凭据，也是「停止」按钮要用的 id。 */
  onRunId?: (runId: string) => void
  /** 断线后带 `Last-Event-ID` 续传（只有后端回 `X-Run-Id` 时才生效）。 */
  resume?: boolean
}

type RunSseResult = "done" | "eof"

/**
 * 读一段 SSE 响应体：按空行分帧、跳过心跳注释、`[DONE]` 结束、错误体转成 `ApiError`。
 * 帧上的 `id:` 用于重连去重：`startSeq` 之前的帧直接跳过（后端会把没确认的帧重发一遍）。
 */
async function readSseBody(
  body: ReadableStream<Uint8Array>,
  options: {
    onFrame: (frame: Record<string, unknown>) => void
    startSeq: number
    onSeq: (seq: number) => void
  }
): Promise<RunSseResult> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  let streamError: ApiError | null = null
  let seq = options.startSeq

  const handleFrame = (rawFrame: string): boolean => {
    const dataLines: string[] = []
    let frameSeq = 0
    for (const line of rawFrame.split("\n")) {
      // 以 `:` 开头是 SSE 注释（心跳），必须跳过。
      if (line.startsWith(":")) {
        continue
      }
      if (line.startsWith("id:")) {
        const value = Number.parseInt(line.slice(3).trim(), 10)
        if (Number.isFinite(value)) {
          frameSeq = value
        }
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
      const errorBody = parsed.error
      streamError = new ApiError(
        (errorBody.code as ErrorCode) ?? "internal_error",
        errorBody.message ?? "流式响应中断",
        { requestId: errorBody.request_id ?? null, detail: errorBody.detail }
      )
      return true
    }

    // 续传补发的帧：序号不大于已渲染过的一律跳过，否则界面会把同一段正文再叠一遍。
    if (frameSeq > 0) {
      if (frameSeq <= seq) {
        return false
      }
      seq = frameSeq
      options.onSeq(seq)
    }

    if (typeof parsed === "object" && parsed !== null) {
      options.onFrame(parsed as Record<string, unknown>)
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
          return "done"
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
  return "eof"
}

/** 手写 SSE 解析（`/v1/chat/completions` 与 `/v1/agent/chat` 共用）：按空行分帧，断线可续。 */
async function runSse(
  endpoint: string,
  payload: Record<string, unknown>,
  options: RunSseOptions
): Promise<void> {
  const { signal, onStart, onFrame, onRunId, resume = false } = options

  let runId: string | null = null
  let lastSeq = 0
  let resumes = 0

  for (;;) {
    let response: Response
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        ...authHeaders(),
      }
      if (runId !== null) {
        headers["X-Run-Id"] = runId
        headers["Last-Event-ID"] = String(lastSeq)
      }
      response = await fetch(endpoint, {
        method: "POST",
        headers,
        body: JSON.stringify({ ...payload, stream: true }),
        signal,
      })
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        throw new ApiError("aborted", "请求已取消")
      }
      if (resume && runId !== null && resumes < MAX_RESUMES) {
        resumes += 1
        await sleep(RESUME_BACKOFF_MS * resumes)
        continue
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

    const headerRunId = response.headers.get("X-Run-Id")
    if (headerRunId !== null && runId === null) {
      runId = headerRunId
      onRunId?.(headerRunId)
    }
    // 请求号只在第一次连接时回调：重连是新请求会带新号，覆盖它只会误导排查。
    if (resumes === 0) {
      onStart?.(response.headers.get("X-Request-ID"))
    }

    const result = await readSseBody(response.body, {
      onFrame,
      startSeq: lastSeq,
      onSeq: (seq) => {
        lastSeq = seq
      },
    })
    if (result === "done") {
      return
    }

    // 没收到 `[DONE]` 就结束：能确认是同一条 run 才续传，否则当作正常收尾（纯文本对话本来就没有 run id）。
    if (!resume || runId === null || resumes >= MAX_RESUMES) {
      return
    }
    resumes += 1
    await sleep(RESUME_BACKOFF_MS * resumes)
  }
}

/** 流式对话（纯文本）。正文在 `choices[0].delta.content`，用量在收尾帧的 `usage`。 */
export async function streamChat(options: StreamChatOptions): Promise<string> {
  const {
    onStart,
    onDelta,
    onReasoning,
    onModel,
    onUsage,
    onCompacted,
    onWebSearch,
    onWebThink,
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
      // 压缩帧没有 `choices`，必须在读 `chunk` 之前分派，
      // 否则会被当成空正文帧静默丢掉，摘要留不下来。
      if (frame.type === "context_compacted") {
        onCompacted?.(readCompacted(frame))
        return
      }
      // 搜索帧同理：没有 `choices`，且它在正文之前到。
      if (frame.type === "web_search") {
        onWebSearch?.(readWebSearch(frame))
        return
      }
      // 联网前的思考增量：决策模型边想边发，按到达顺序拼进对应的思考块。
      if (frame.type === "web_think") {
        const delta = frame.delta
        if (typeof delta === "string" && delta.length > 0) {
          onWebThink?.(delta)
        }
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

/** 一次工具调用（字段对齐 AG-UI 的 ToolCallStart，但保持后端的 snake_case）。 */
export type AgentToolCall = {
  step: number
  toolCallId: string
  toolName: string
  /** 模型给的原始 JSON 字符串。**不在这一层解析** —— 展示的是模型的原话。 */
  arguments: string
}

/** 一次写操作在等批准；帧里**没有工具参数副本**，要展示就从 `toolCallId` 去找那条 `tool_call`。 */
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
 * 审批结局：前两个是用户给的，后三个是服务端产生的（`rejected` = 你不让，`unavailable` = 没人答复，
 * `cancelled` = 会话断了）；界面必须分开说，否则用户会以为工具自己坏了。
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
  /** 审批结局；`null` = 这次不需要审批。必须和 `ok` 分开：`ok === false` 有多种原因。 */
  approval: AgentApprovalOutcome | null
  /** 这次调用带回的待办清单（只有 `todo_write` 有）；空数组 = 没给清单，和「给了但是空」一样。 */
  todos: AgentTodoItem[]
}

/** 待办一项：**没有 id**（整份清单替换式更新），`content` 在同一份清单里唯一，前端拿它当 key。 */
export type AgentTodoStatus = "pending" | "in_progress" | "completed"

export type AgentTodoItem = {
  content: string
  status: AgentTodoStatus
}

/** 护栏为什么停下。`final` 之外的两个都意味着答案是被截断的。 */
export type AgentStopReason = "final" | "max_steps" | "token_budget"

/** 一次上下文压缩的结果：早期若干条消息被换成 `summary` 这一条；流式与非流式共用一个形状。 */
export type ContextCompaction = {
  /** 被压掉的那段历史浓缩成的摘要，下一轮请求原样带回（`context_summary`）。 */
  summary: string
  /** 被换掉的原文条数。界面上的压缩角标按它累加。 */
  dropped: number
  /** 压缩后留下的条数（含那条摘要消息）。 */
  kept: number
}

/** 流式 `context_compacted` 帧；`reason` 是 `string` 不是字面量（前端只展示，不分支）。 */
export type AgentContextCompacted = ContextCompaction & {
  /** 压下去的原因。目前只有 `overflow`（撞了上下文窗口）。 */
  reason: string
}

/** 流式 `thinking` 帧（推理模型）：整段一次到，不是一步，步数计数器不认它。 */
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
  /** 上下文被压缩一段时回调（在正文帧之前），一轮可能不止一次。 */
  onCompacted?: (event: AgentContextCompacted) => void
  onFinished?: (event: AgentFinished) => void
  /** 响应头带 `X-Run-Id` 时回调一次：续传与「停止」都用它。 */
  onRunId?: (runId: string) => void
  /** 服务端确认取消（`run_cancelled` 帧）：调用方据此区分「用户停的」与「出错的」。 */
  onCancelled?: () => void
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

/** 帧里的 `data` 对象（不发给模型的结构化附带信息）；不是对象一律当没有。 */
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

/** 待办清单的白名单读取；`chat-session.ts` 也用它（SSE 帧与库里 `meta` 两条路径共用一份校验）。 */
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
    // 认不出的条目只丢这一条，不是整份清单丢（整份丢会让面板刷新后凭空消失）。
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
    // `data.todos` 只有 `todo_write` 会给；不给空数组，界面用长度判断有没有清单。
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

/** `context_compacted` 帧 → `AgentContextCompacted`；字段读不到就当没有，不让整条流断。 */
function readCompacted(record: Record<string, unknown>): AgentContextCompacted {
  return {
    summary: readString(record, "summary"),
    dropped: readNumber(record, "dropped"),
    kept: readNumber(record, "kept"),
    reason: readString(record, "reason"),
  }
}

/** `web_search` 帧 → `WebSearchReport`；坏条目跳过而不是整帧丢。 */
function readWebSearch(record: Record<string, unknown>): WebSearchReport {
  const rawResults = record.results
  const results: WebSearchHit[] = []
  if (Array.isArray(rawResults)) {
    for (const entry of rawResults) {
      if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
        continue
      }
      const hit = entry as Record<string, unknown>
      const url = readString(hit, "url")
      if (url.length === 0) {
        continue
      }
      results.push({
        title: readString(hit, "title"),
        url,
        snippet: readString(hit, "snippet"),
      })
    }
  }
  const error = record.error
  return {
    action: record.action === "fetch" ? "fetch" : "search",
    query: readString(record, "query"),
    results,
    elapsedMs: readNumber(record, "elapsed_ms"),
    truncated: record.truncated === true,
    chars: readNumber(record, "chars"),
    error: typeof error === "string" && error.length > 0 ? error : null,
  }
}

/**
 * 流式对话 + 工具调用（`POST /v1/agent/chat`）：除正文帧外还有带 `type` 的帧
 * （`tool_call` / `tool_result` / `approval_request` / `context_compacted` / `agent_finished`），
 * 必须先看 `type` 再看 OpenAI 字段，否则工具帧会被当成空正文帧静默丢掉。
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
    onRunId,
    onCancelled,
    signal,
    ...payload
  } = options

  let fullText = ""
  let modelReported = false

  await runSse("/v1/agent/chat", payload, {
    signal,
    onStart,
    onRunId,
    resume: true,
    onFrame: (frame) => {
      const type = typeof frame.type === "string" ? frame.type : ""
      if (type === "thinking") {
        // 先于 `tool_call` 分派：思考帧没有 `choices`，落到兜底就是空正文帧。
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
        // 必须在这里分派：压缩帧没有 `choices`，落到兜底就是空正文帧。
        onCompacted?.(readCompacted(frame))
        return
      }
      if (type === "agent_finished") {
        onFinished?.(readFinished(frame))
        return
      }
      if (type === "step_started") {
        // 目前不单独渲染；保留分支是为了让「哪些帧已知」显式，而不是靠兜底吞掉。
        return
      }
      if (type === "run_cancelled") {
        // 服务端确认停止：帧之后流会收尾，这里只把「是用户停的」告诉调用方。
        onCancelled?.()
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

/** 类型守卫，让页面里能写 `if (error instanceof ApiError)` 之外的分支。 */
export function isAbortError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "aborted"
}

/** 把 JSON 字符串解析成对象；返回 `{value}` / `{error}` 而不是抛异常。 */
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
