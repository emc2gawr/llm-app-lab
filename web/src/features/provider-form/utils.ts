import { ApiError } from "@/lib/api"

/** 与后端 `store.py` 的 id 规则一致：小写字母开头，最长 32 位。 */
export const PROVIDER_ID_PATTERN = /^[a-z][a-z0-9-]{0,31}$/

/** 422 时 `detail` 是后端给的人话（哪个字段、什么规则），比 message 有用。 */
export function messageOf(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422 && typeof error.detail === "string") {
      return error.detail
    }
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
