/**
 * 问答页：带强制引用的 RAG 答案。
 *
 * 与检索页共用 `RagWorkspaceProvider` 里的参数、检索实例、问答实例：
 * - 参数栏改这里，检索页跟着变（同一个后端参数，没必要设两遍）；
 * - 「同页上下文」不再只是滚动，而是切回检索页并直接重查 —— 这是拆 tab
 *   之后唯一需要特殊处理的地方，见 provider 里的 `searchSimilar`；
 * - `ask` 实例与输入框内容都提在 provider 里，所以点「同页上下文」跳走、
 *   看完原文再切回来，答案、轮次和问题都还在。
 */

import { PageHeader } from "@/components/page-header"
import { AskSection } from "@/features/rag/ask-section"
import { useRagWorkspace } from "@/features/rag/rag-workspace-context"

export function AskPage() {
  const { params, setParams, ask, question, setQuestion, searchSimilar } =
    useRagWorkspace()

  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="问答" />

      <AskSection
        params={params}
        onParamsChange={setParams}
        ask={ask}
        question={question}
        onQuestionChange={setQuestion}
        onSearchSimilar={searchSimilar}
      />
    </div>
  )
}
