/**
 * 检索 / 问答 两页共享状态的持有者。
 *
 * 挂载位置在 `App.tsx` 的内容区外层，所以切 tab 不会把它卸载 ——
 * 这正是「切走再切回来结果还在」的原因。四样共享状态见
 * `rag-workspace-context.ts` 的注释。
 */

import { useCallback, useMemo, useState } from "react"

import { ASK_MODEL_STORAGE_KEY, type SearchMode } from "@/lib/api"
import { useModelCatalog } from "@/features/chat/use-model-catalog"
import { DEFAULT_ASK_QUESTION } from "@/features/rag/ask-samples"
import {
  RagWorkspaceContext,
  type RagWorkspaceValue,
} from "@/features/rag/rag-workspace-context"
import { useAsk, useSearch } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"

/** 与后端 `TOP_K` 默认值一致（`src/lab/core/config.py` 里是 5）。 */
const DEFAULT_PARAMS: RagParams = {
  topK: 5,
  mode: "hybrid",
  rerank: true,
}

/** 检索页输入框的默认值 —— 一条真能在现有语料里命中的问句。 */
const DEFAULT_QUERY = "检索增强生成怎么解决长尾知识"

export function RagWorkspaceProvider({
  children,
  onOpenSearch,
  openKnowledge,
}: {
  children: React.ReactNode
  /** 切到检索页。问答页的「同页上下文」靠它跨 tab。 */
  onOpenSearch: () => void
  /** 切到知识库页。检索页顶部的入口靠它跨 tab。 */
  openKnowledge: () => void
}) {
  const [params, setParams] = useState<RagParams>(DEFAULT_PARAMS)
  const [query, setQuery] = useState(DEFAULT_QUERY)
  const search = useSearch()
  const ask = useAsk()
  const [question, setQuestion] = useState(DEFAULT_ASK_QUESTION)
  // 模型目录与「当前选中」放一起：目录要跟着设置抽屉开关重新拉
  // （用户可能刚在里面加了 provider），这个时机只有 hook 里知道。
  const askCatalog = useModelCatalog(ASK_MODEL_STORAGE_KEY)

  const searchSimilar = useCallback(
    (nextQuery: string, mode: SearchMode) => {
      const next: RagParams = { ...params, mode }
      setParams(next)
      setQuery(nextQuery)
      void search.run(nextQuery, next)
      onOpenSearch()
      // 切 tab 后检索区块还没挂载，只能等这一帧渲染完再滚。
      // 双层 rAF：第一层等 React 提交，第二层等浏览器完成布局。
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          document
            .getElementById("rag-search-section")
            ?.scrollIntoView({ behavior: "smooth", block: "start" })
        })
      })
    },
    [params, search, onOpenSearch]
  )

  const value = useMemo<RagWorkspaceValue>(
    () => ({
      params,
      setParams,
      query,
      setQuery,
      search,
      ask,
      question,
      setQuestion,
      askModel: askCatalog.selected,
      setAskModel: askCatalog.setSelected,
      askModelCatalog: askCatalog.state,
      searchSimilar,
      openKnowledge,
    }),
    [
      params,
      query,
      search,
      ask,
      question,
      askCatalog.selected,
      askCatalog.setSelected,
      askCatalog.state,
      searchSimilar,
      openKnowledge,
    ]
  )

  return (
    <RagWorkspaceContext.Provider value={value}>
      {children}
    </RagWorkspaceContext.Provider>
  )
}
