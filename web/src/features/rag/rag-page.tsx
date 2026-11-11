/**
 * 检索页：上传文档 + 检索。
 *
 * 2026-11-09 调整：原先「上传 → 检索 → 问答」三块同页（交接文档 §8.5 的
 * 因果链叙事），按用户要求拆成两个 tab —— 检索页和问答页。
 * 拆开之后三条联系靠 `RagWorkspaceProvider` 维持：
 * - 参数栏（返回条数 / 模式 / 精排）两边是同一份值，不会出现「检索 k=10、
 *   问答 k=5」这种解释不清的差异；
 * - 命中列表活在这一页，切到问答再切回来还在；
 * - 问答页的「同页上下文」会切回这一页、填好检索词并重查。
 *
 * 上传留在这一页：先有语料才能检索，它是检索的前置条件，不是问答的前置条件。
 */

import { PageHeader } from "@/components/page-header"
import { IndexInfoBar } from "@/features/rag/index-info"
import { SearchSection } from "@/features/rag/search-section"
import { UploadSection } from "@/features/rag/upload-section"
import { useIndexInfo } from "@/features/rag/use-index-info"
import { useRagWorkspace } from "@/features/rag/rag-workspace-context"

export function RagPage() {
  const { params, setParams, query, setQuery, search } = useRagWorkspace()
  // 这一页没有「换索引模型」的开关，只有一条说明。信息条就是那个说明的
  // 落点：用户看到问答页能选模型、这里不能，第一反应是「漏了」。
  const indexInfo = useIndexInfo()

  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="检索" />

      <IndexInfoBar state={indexInfo.state} />

      <UploadSection />

      <div id="rag-search-section" className="flex flex-col gap-4">
        <SearchSection
          params={params}
          onParamsChange={setParams}
          search={search}
          query={query}
          onQueryChange={setQuery}
        />
      </div>
    </div>
  )
}
