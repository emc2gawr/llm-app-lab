import { ApiError, type BalanceConfigPublic } from "@/lib/api"

/** 与后端 `store.py` 的 id 规则一致：小写字母开头，最长 32 位。 */
export const PROVIDER_ID_PATTERN = /^[a-z][a-z0-9-]{0,31}$/

/**
 * 错误 → 一句能读的话：用 `displayMessage`（`message` 才是给人看的完整句子，422 的 `detail` 常常只是那个字段值）。
 * 别改回「422 取 detail」：真机上那只会在表单底下显示一个光秃秃的字段值。
 */
export function messageOf(error: unknown): string {
  if (error instanceof ApiError) {
    return error.displayMessage
  }
  return "无法连接到后端服务"
}

/** 换行分隔的手填 ID → 数组。去空行、去重、保持顺序。 */
export function parseManualIds(raw: string): string[] {
  const seen = new Set<string>()
  for (const line of raw.split("\n")) {
    const value = line.trim()
    if (value !== "") {
      seen.add(value)
    }
  }
  return [...seen]
}

/** 合并两组模型 ID：保留先出现的顺序，去重。 */
export function mergeModels(current: string[], extra: string[]): string[] {
  const merged = [...current]
  const seen = new Set(current)
  for (const model of extra) {
    if (!seen.has(model)) {
      seen.add(model)
      merged.push(model)
    }
  }
  return merged
}

/**
 * 两份余额配置是否等价：等价就不在 PATCH 里带 `balance`，让后端「不传 = 保持」生效。
 * `url`/`path` 缺省按空串比，`per_unit` 缺省按 1 比（旧配置可能没有这个字段）。
 */
export function sameBalanceConfig(
  left: BalanceConfigPublic | null,
  right: BalanceConfigPublic | null
): boolean {
  if (left === null || right === null) {
    return left === right
  }
  const perUnit = (value: number | undefined) => (value == null ? 1 : value)
  return (
    left.preset === right.preset &&
    left.unit === right.unit &&
    (left.url ?? "") === (right.url ?? "") &&
    (left.path ?? "") === (right.path ?? "") &&
    perUnit(left.per_unit) === perUnit(right.per_unit)
  )
}
