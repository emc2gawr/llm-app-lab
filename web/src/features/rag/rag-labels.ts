/** 检索模式的中文标签；原始值挂在 title 里备查。 */

import type { SearchMode } from "@/lib/api"

const MODE_LABELS: Record<SearchMode, string> = {
  vector: "向量",
  bm25: "关键词",
  hybrid: "混合",
}

export function modeLabel(mode: SearchMode): string {
  return MODE_LABELS[mode] ?? mode
}
