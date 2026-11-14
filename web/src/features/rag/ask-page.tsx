/**
 * 问答页：带强制引用的 RAG 答案。
 *
 * 与检索页共用 `RagWorkspaceProvider` 里的参数、检索实例、问答实例：
 * - 参数栏改这里，检索页跟着变（同一个后端参数，没必要设两遍）；
 * - 「同页上下文」不再只是滚动，而是切回检索页并直接重查 —— 这是拆 tab
 *   之后唯一需要特殊处理的地方，见 provider 里的 `searchSimilar`；
 * - `ask` 实例与输入框内容都提在 provider 里，所以点「同页上下文」跳走、
 *   看完原文再切回来，答案、轮次和问题都还在。
 *
 * ## 2026-11-15：36rem 窄列
 *
 * 这一页比检索页更窄（36rem 对 52rem）。问答是**读**的页面：答案段落是
 * 连续中文，超过 40 个汉字一行就开始丢行，眼睛回行会串。检索页要摆下
 * 摘要 + 元信息 + 相似度条，36rem 塞不进，所以那页是 52rem。
 */

import { PageHeader } from "@/components/page-header"
import { AskSection } from "@/features/rag/ask-section"
import { IndexInfoBar } from "@/features/rag/index-info"
import { useIndexInfo } from "@/features/rag/use-index-info"
import { useRagWorkspace } from "@/features/rag/rag-workspace-context"

export function AskPage() {
  const {
    params,
    setParams,
    ask,
    question,
    setQuestion,
    askModel,
    setAskModel,
    askModelCatalog,
    searchSimilar,
  } = useRagWorkspace()
  // 这一页能换「生成模型」，但不能换「索引模型」——信息条把后半句说清楚。
  const indexInfo = useIndexInfo()

  return (
    <div className="mx-auto flex w-full max-w-[36rem] flex-col px-6 pb-16 pt-4">
      {/* 页头与索引说明是一件事的两行：标题 + 它的注解。用 mt-1 / mt-2 绑紧，
          再和下面的 composer 拉开 mt-5 —— 否则说明行会飘在两者中间，
          看起来像谁都不属于。 */}
      <PageHeader
        title="问答"
        description="答案强制带引用；索引模型固定，生成模型可换。"
        className="[&_h1]:text-[19px]"
      />
      <div className="mt-2">
        <IndexInfoBar state={indexInfo.state} />
      </div>

      <div className="mt-5 flex flex-col">
        <AskSection
          params={params}
          onParamsChange={setParams}
          ask={ask}
          question={question}
          onQuestionChange={setQuestion}
          askModel={askModel}
          onAskModelChange={setAskModel}
          askModelCatalog={askModelCatalog}
          onSearchSimilar={searchSimilar}
        />
      </div>
    </div>
  )
}
