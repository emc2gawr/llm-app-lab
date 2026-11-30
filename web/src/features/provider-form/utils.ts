import { ApiError, type BalanceConfigPublic } from "@/lib/api"

/** 与后端 `store.py` 的 id 规则一致：小写字母开头，最长 32 位。 */
export const PROVIDER_ID_PATTERN = /^[a-z][a-z0-9-]{0,31}$/

/**
 * 错误 → 一句能读的话。
 *
 * 后端统一错误体是 `{error: {code, message, request_id, detail}}`：**`message`
 * 才是给人看的完整句子**（「API 地址必须以 http:// 或 https:// 开头」），
 * `detail` 是附加数据 —— 422 时常常只是出问题的那个值（`"not-a-url"`）或
 * Pydantic 的字段清单。这里一律用 `displayMessage`（它还会把 internal_error /
 * config_error 遮蔽成「服务内部错误，已记录」，不泄漏实现细节）。
 *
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
 * 两份余额配置是否等价。
 *
 * 用来判断编辑时「这组字段到底动没动」：等价就不在 PATCH 里带 `balance`，
 * 让后端的「不传 = 保持」生效。`url`/`path` 只在 custom 下有意义，缺省按空串
 * 比；`per_unit` 缺省按 1 比（旧配置可能没有这个字段）。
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
