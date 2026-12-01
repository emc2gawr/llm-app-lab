/** 检索页与问答页共享的状态：params、query/search、searchSimilar、ask/question、模型与跨 tab 跳转；切 tab 会卸载页面组件，状态留页面里会丢。 */

import { createContext, useContext } from "react"

import type { SearchMode } from "@/lib/api"
import type { ModelCatalogState } from "@/features/chat/use-model-catalog"
import type { RagParams, useAsk, useSearch } from "@/features/rag/use-rag"

export type RagWorkspaceValue = {
  params: RagParams
  setParams: (next: RagParams) => void
  query: string
  setQuery: (next: string) => void
  search: ReturnType<typeof useSearch>
  ask: ReturnType<typeof useAsk>
  /** 问答页输入框里的问题，也要跨 tab 保住。 */
  question: string
  setQuestion: (next: string) => void
/** 问答页生成模型（空串 = 后端默认部署）；独立于对话页的 `lab.selectedModel`。 */
  askModel: string
  setAskModel: (next: string) => void
  /** 模型目录三态，给选择器渲染「加载中 / 只有默认 / 全部」。 */
  askModelCatalog: ModelCatalogState
  /** 问答页「同页上下文」：换检索词、切模式、跳到检索页重查。 */
  searchSimilar: (query: string, mode: SearchMode) => void
/** 切到知识库页（跨 tab 跳转，不需要携带参数）。 */
  openKnowledge: () => void
}

export const RagWorkspaceContext = createContext<RagWorkspaceValue | null>(null)

/** 读共享状态；没有 Provider 时抛错而不是静默降级。 */
export function useRagWorkspace(): RagWorkspaceValue {
  const value = useContext(RagWorkspaceContext)
  if (value === null) {
    throw new Error("useRagWorkspace 必须在 <RagWorkspaceProvider> 内部使用")
  }
  return value
}
