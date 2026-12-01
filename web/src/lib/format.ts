/** 数字 / 时间 / 容量的格式化；`cost_usd` 常小到 1e-5，`toFixed(2)` 会把它显示成 $0.00。 */

/** 美元金额；精度按量级自适应（成本可低至 1e-7，固定 2 位会显示成 `$0.00`）。 */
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

/** 完整精度，用于 tooltip / 明细表。 */
export function formatUsdExact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return `$${value.toFixed(10)}`
}

/** 毫秒 → `123 ms` / `1.23 s`；超过 1 分钟也继续用秒。 */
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

/** 整数带千分位；固定 en-US，避免 locale 变化导致表格宽度跳动。 */
export function formatInt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return INT_FORMATTER.format(Math.round(value))
}

/** 大数字缩写 `1.2k` / `3.4M`，只用于空间紧张的 KPI 卡。 */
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

/** 比例（0–1，不是已乘 100 的数）→ 百分比。 */
export function formatPct(
  value: number | null | undefined,
  digits = 1
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—"
  }
  return `${(value * 100).toFixed(digits)}%`
}

/** 比例 → `Progress` 需要的 0–100，并夹在合法区间内。 */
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

/** 余弦距离 → 相似度（1−distance）；不用 `score`，它在 vector/bm25/hybrid 之间不可比。 */
export function distanceToSimilarity(
  distance: number | null | undefined
): number | null {
  if (distance === null || distance === undefined || !Number.isFinite(distance)) {
    return null
  }
  return 1 - distance
}

/** 截断长文本，用于卡片摘要。 */
export function truncate(text: string, max: number): string {
  if (text.length <= max) {
    return text
  }
  return `${text.slice(0, max).trimEnd()}…`
}
