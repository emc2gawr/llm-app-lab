/**
 * 检索页与问答页共享的那一份状态。
 *
 * 拆成两个 tab 之后，原来的「页面内持有」不成立了：问答页上的
 * 「同页上下文」按钮要把片段送回检索页再查一次，两个页面之间没有
 * 父子关系，只能把状态提到共同祖先。
 *
 * 共享的东西只有这些，别的都留在各自页面里：
 * 1. `params`（返回条数 / 模式 / 精排）—— 检索与问答的 `top_k` 是同一个
 *    后端参数，各存一份必然出现「检索 k=10、问答 k=5」这种解释不清的差异；
 * 2. `query` 与 `search` 实例 —— 「同页上下文」要预填检索词并把结果画出来，
 *    状态必须在页面之外，否则写进去的是另一个没人读的实例；
 * 3. `searchSimilar` 把上面两件事合成一次动作，供问答页调用；
 * 4. `ask` 实例与 `question` —— 「同页上下文」点下去就会离开问答页，
 *    答案、轮次、`session_id` 若挂在页面里，回来时全没了（多轮还会被莫名
 *    重开）。提到这一层，切过去看一眼原文再回来，答案和轮次都还在。
 *
 * 顺带修好一个原本没兑现的承诺：`App.tsx` 注释里说切走再切回来不丢结果，
 * 但页面组件在切换时会被卸载。状态提到这一层之后，切到问答再切回检索，
 * 命中列表还在；问答页来回切，答案也还在。
 *
 * 为什么这个文件里没有组件：本仓 oxlint 开了
 * `react-refresh/only-export-components`，一个文件同时导出组件和 hook
 * 会新增 warning，而基线的 6 个 warning 都是第三方文件的，新增即回归。
 * 所以规范是「能导出 hook 的文件不放组件」，provider 见
 * `rag-workspace-provider.tsx`。
 */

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
  /**
   * 问答页「生成段」用的模型（空串 = 后端默认部署）。
   *
   * 为什么提到这一层而不是留在 AskSection：`useAsk()` 的实例在这一层
   * （理由见上面第 4 条），`run(question, params, model)` 的第三个参数必须
   * 与实例同源，否则「切走再切回来」时模型选择与答案会来自两次不同的选择。
   *
   * 与对话页的模型分开存（`lab.askModel` vs `lab.selectedModel`）：
   * 「聊天想用便宜的」「问答想用准的」是两个独立决定。
   */
  askModel: string
  setAskModel: (next: string) => void
  /** 模型目录三态，给选择器渲染「加载中 / 只有默认 / 全部」。 */
  askModelCatalog: ModelCatalogState
  /** 问答页「同页上下文」：换检索词、切模式、跳到检索页重查。 */
  searchSimilar: (query: string, mode: SearchMode) => void
  /**
   * 切到知识库页。
   *
   * 与 `onOpenSearch` 同性质：跨 tab 跳转，而 tab 状态在 `App.tsx` 手里。
   * 收窄成无参 —— 跳过去之后没有"带什么过去"的需求，知识库页自己拉列表。
   */
  openKnowledge: () => void
}

export const RagWorkspaceContext = createContext<RagWorkspaceValue | null>(null)

/**
 * 读共享状态。故意在没有 Provider 时抛错，而不是返回一个空默认值：
 * 静默降级会让「点了同页上下文没反应」这类 bug 极难定位。
 */
export function useRagWorkspace(): RagWorkspaceValue {
  const value = useContext(RagWorkspaceContext)
  if (value === null) {
    throw new Error("useRagWorkspace 必须在 <RagWorkspaceProvider> 内部使用")
  }
  return value
}
