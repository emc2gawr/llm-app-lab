/**
 * 数字 / 时间 / 容量的格式化。
 *
 * 为什么单独一个文件：这些规则会被 5 个页面共用，写在页面里必然出现
 * "成本一位页面显示 $0.00、另一位显示 $0.0001234567" 这种不一致。
 * 更实际的原因是 `cost_usd` 的值小到 1e-5 量级，`toFixed(2)` 会把所有
 * 真实成本都显示成 0.00 —— 这个坑必须在一个地方统一堵住。
 */

/**
 * 美元金额。成本量级从 1e-7 到 1 都有，所以精度按大小自适应：
 * 固定 2 位小数会把一次真实调用显示成 `$0.00`，等于把成本信息抹掉。
 */
export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  const abs = Math.abs(value)
  if (abs === 0) {
    return "$0.00"
  }
  if (abs >= 1) {
    return `$${value.toFixed(2)}`
  }
  if (abs >= 0.01) {
    return `$${value.toFixed(4)}`
  }
  if (abs >= 0.0001) {
    return `$${value.toFixed(6)}`
  }
  return `$${value.toFixed(8)}`
}

/** 完整精度，用于 tooltip / 明细表，避免"页面显示 0 但账单不为 0"。 */
export function formatUsdExact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return `$${value.toFixed(10)}`
}

/** 毫秒 → `123 ms` / `1.23 s`。超过 1 分钟也继续用秒，运维场景下秒更直观。 */
export function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  if (value < 1000) {
    return `${Math.round(value)} ms`
  }
  return `${(value / 1000).toFixed(2)} s`
}

const INT_FORMATTER = new Intl.NumberFormat("en-US")

/** 整数带千分位。固定 en-US，避免不同浏览器 locale 导致表格宽度跳动。 */
export function formatInt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return INT_FORMATTER.format(Math.round(value))
}

/** 大数字缩写：`1.2k` / `3.4M`。只用于 KPI 卡这种空间紧张的位置。 */
export function formatCompact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  const abs = Math.abs(value)
  if (abs < 1000) {
    return String(Math.round(value))
  }
  if (abs < 1_000_000) {
    return `${(value / 1000).toFixed(1)}k`
  }
  return `${(value / 1_000_000).toFixed(1)}M`
}

/**
 * 比例 → 百分比。**入参是 0–1 的比例**，不是已经乘过 100 的数。
 * 这样调用处永远写 `formatPct(rerank.overlap)`，不需要在调用点想"这个字段是不是百分比"。
 */
export function formatPct(
  value: number | null | undefined,
  digits = 1
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return `${(value * 100).toFixed(digits)}%`
}

/** 0–1 的比例转成 `Progress` 需要的 0–100，并夹在合法区间内。 */
export function toProgressValue(
  value: number | null | undefined,
  min = 0,
  max = 1
): number {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return 0
  }
  const ratio = (value - min) / (max - min)
  return Math.min(100, Math.max(0, ratio * 100))
}

/** 字节数。 */
export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  const units = ["B", "KB", "MB", "GB"]
  let amount = value
  let unitIndex = 0
  while (amount >= 1024 && unitIndex < units.length - 1) {
    amount /= 1024
    unitIndex += 1
  }
  const digits = unitIndex === 0 ? 0 : 1
  return `${amount.toFixed(digits)} ${units[unitIndex]}`
}

/** Unix 秒（后端 `created` 字段）→ `HH:MM:SS`。 */
export function formatUnixTime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "—"
  }
  return new Date(seconds * 1000).toLocaleTimeString("zh-CN", {
    hour12: false,
  })
}

/**
 * 距离 → 相似度。`distance` 是余弦距离（越小越像），界面用进度条表达
 * "有多像"时要用 1−distance，而不是后端返回的 `score`。
 *
 * 为什么不直接用 `score`：`score` 在 vector=1−distance、bm25=原始分、
 * hybrid=RRF 分之间不可比，做进度条会让三个模式互相矛盾。
 */
export function distanceToSimilarity(
  distance: number | null | undefined
): number | null {
  if (distance === null || distance === undefined || !Number.isFinite(distance)) {
    return null
  }
  return 1 - distance
}

/** 截断长文本，用于卡片摘要。保留原意，不做省略号以外的改动。 */
export function truncate(text: string, max: number): string {
  if (text.length <= max) {
    return text
  }
  return `${text.slice(0, max).trimEnd()}…`
}
