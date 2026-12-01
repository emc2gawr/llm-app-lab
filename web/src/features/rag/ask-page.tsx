/** 问答页：带强制引用的 RAG 答案；参数、检索与问答实例都来自 `RagWorkspaceProvider`。 */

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
