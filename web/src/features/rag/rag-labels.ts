/**
 * 检索模式的中文标签。
 *
 * 单独的 .ts 文件而不是塞进组件文件：`react/only-export-components`
 * 不允许一个文件既导出组件又导出普通函数。
 *
 * 后端返回的是 `vector` / `bm25` / `hybrid`，这些是给开发者看的值，
 * 界面上要显示成人能读的词；原始值挂在 title 里备查。
 */

import type { SearchMode } from "@/lib/api"

const MODE_LABELS: Record<SearchMode, string> = {
  vector: "向量",
  bm25: "关键词",
  hybrid: "混合",
}

export function modeLabel(mode: SearchMode): string {
  return MODE_LABELS[mode] ?? mode
}
