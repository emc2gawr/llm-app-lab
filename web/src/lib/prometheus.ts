/**
 * 从 `/metrics` 的 Prometheus 文本里读出仪表盘要用的几个结论性数字。
 *
 * 为什么不直接把原文丢给界面：那个端点是给 Prometheus 抓的，QPS / P95 / 错误率
 * 都该在查询侧用 PromQL 算（`lab/core/metrics.py` 的模块 docstring 就是这么写的）。
 * 但仪表盘要回答的是「现在好不好」，读者只关心三个数：请求数、错误率、平均耗时。
 * 为了三个数去起一套 PromQL 是过度设计，在浏览器里把样本翻成人眼能读的数刚好。
 *
 * 代价说清楚：这里算的是**进程启动以来的累计平均**，不是时间窗口内的瞬时值。
 * 窗口内的 QPS 曲线要看 Prometheus；这一页只给「总共多少、坏了多少」。
 *
 * 解析只认 `llm_gateway_*` 三类指标，不认识的样本直接忽略 —— 后端以后加指标，
 * 这个文件不该跟着崩。
 */

/** 仪表盘用的 HTTP 层读数。全部来自 `/metrics`，进程内累计。 */
export type HttpMetrics = {
  /** 请求总数（含所有状态码，不含 `/metrics` 自身的抓取）。 */
  requests: number
  /** 4xx 条数（客户端问题：缺令牌、参数错）。 */
  clientErrors: number
  /** 5xx 条数（服务端问题，仪表盘要红的就是它）。 */
  serverErrors: number
  /** 平均耗时（毫秒）；没有样本时为 null。 */
  avgDurationMs: number | null
  /** 当前正在处理的请求数。 */
  inFlight: number
}

/** 一行样本：`name{labels} value`，labels 可省。 */
const SAMPLE_LINE = /^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?[ \t]+(\S+)$/

function statusOf(labels: string): number | null {
  const match = /status="(\d{3})"/.exec(labels)
  return match === null ? null : Number(match[1])
}

export function parseHttpMetrics(text: string): HttpMetrics {
  let requests = 0
  let clientErrors = 0
  let serverErrors = 0
  let durationSum = 0
  let durationCount = 0
  let inFlight = 0

  for (const rawLine of text.split("\n")) {
    const line = rawLine.trim()
    // `# HELP` / `# TYPE` 是注释；空行是分组的留白。
    if (line === "" || line.startsWith("#")) {
      continue
    }
    const match = SAMPLE_LINE.exec(line)
    if (match === null) {
      continue
    }
    const [, name, rawLabels, rawValue] = match
    const labels = rawLabels ?? ""
    const value = Number(rawValue)
    if (!Number.isFinite(value)) {
      continue
    }

    if (name === "llm_gateway_requests_total") {
      requests += value
      const status = statusOf(labels)
      if (status !== null && status >= 500) {
        serverErrors += value
      } else if (status !== null && status >= 400) {
        clientErrors += value
      }
    } else if (name === "llm_gateway_request_duration_seconds_sum") {
      durationSum += value
    } else if (name === "llm_gateway_request_duration_seconds_count") {
      // `_bucket` 也匹配不到这两个名字，所以不用额外排除 le 标签。
      durationCount += value
    } else if (name === "llm_gateway_in_flight_requests") {
      inFlight += value
    }
  }

  return {
    requests,
    clientErrors,
    serverErrors,
    avgDurationMs:
      durationCount > 0 ? (durationSum / durationCount) * 1000 : null,
    inFlight,
  }
}
