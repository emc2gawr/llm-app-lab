/** 检索页：检索参数与命中列表；上传已搬到知识库页。 */

import { DatabaseIcon } from "lucide-react"
import { cn } from "cn"

import { ghostButton } from "@/components/assistant-ui/elements/surfaces"
import { PageHeader } from "@/components/page-header"
import { IndexInfoBar } from "@/features/rag/index-info"
import { SearchSection } from "@/features/rag/search-section"
import { useIndexInfo } from "@/features/rag/use-index-info"
import { useRagWorkspace } from "@/features/rag/rag-workspace-context"

export function RagPage() {
  const { params, setParams, query, setQuery, search, openKnowledge } =
    useRagWorkspace()
  // 这一页没有「换索引模型」的开关，只有一条说明；用户容易以为漏了。
  const indexInfo = useIndexInfo()

  return (
    <div className="mx-auto flex w-full max-w-[52rem] flex-col px-6 pb-16 pt-4">
      {/* 标题与索引说明绑成一组：说明行是标题的注解，不是独立的一块。 */}
      <PageHeader
        title="检索"
        className="[&_h1]:text-[19px]"
        actions={
          <button
            type="button"
            onClick={openKnowledge}
            className={cn(ghostButton, "h-7 gap-1.5 px-2.5 text-[11px]")}
          >
            <DatabaseIcon className="size-3.5" />
            管理知识库文档
          </button>
        }
      />
      <div className="mt-2">
        <IndexInfoBar state={indexInfo.state} />
      </div>

      {/* `rag-search-section` 这个 id 必须保留：问答页的「同页上下文」
          靠它 `scrollIntoView`（见 `rag-workspace-provider.tsx`）。 */}
      <div id="rag-search-section" className="mt-5 flex flex-col">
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
