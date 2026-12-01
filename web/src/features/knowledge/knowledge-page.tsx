/** 知识库页：上传 + 列表 + 删除。 */

import { useCallback } from "react"
import { RefreshCwIcon } from "lucide-react"

import { PageHeader } from "@/components/page-header"
import { StateError, StateLoading } from "@/components/state"
import { DocumentTable } from "@/features/knowledge/document-table"
import { useDocuments } from "@/features/knowledge/use-documents"
import { UploadSection } from "@/features/rag/upload-section"
import { formatInt } from "@/lib/format"
import { cn } from "cn"

const headerAction =
  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-[11px] font-medium text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50"

export function KnowledgePage() {
  const { state, deletingId, deleteError, refresh, remove, dismissDeleteError } =
    useDocuments()

  const handleUploaded = useCallback(() => {
    refresh()
  }, [refresh])

  const loading = state.phase === "loading"
  // 份数只在 ready 时显示；loading/error 给 `undefined`，不显示可能过期的数字。
  const description =
    state.phase === "ready" ? `${formatInt(state.total)} 份文档` : undefined

  return (
    <div className="mx-auto flex w-full max-w-[52rem] flex-col px-6 pb-16 pt-4">
      {/* 页首行：标题 + 说明 + 动作，同一条基线。标题压到 19px —— 页面已经
          窄，20px 的标题在这条列里比下面的文件名响太多。 */}
      <PageHeader
        title="知识库"
        description={description}
        className="[&_h1]:text-[19px]"
        actions={
          <button
            type="button"
            className={headerAction}
            onClick={refresh}
            disabled={loading}
          >
            <RefreshCwIcon className="size-3.5" />
            刷新
          </button>
        }
      />

      {/* 投放区自己就是容器（虚线），不再套 Panel。 */}
      <div className="mt-6">
        <UploadSection onUploaded={handleUploaded} />
      </div>

      {deleteError ? (
      // 删除失败只报这一条，不整块替换列表（列表本身仍可读）。
        <div className="mt-4 flex items-start justify-between gap-3 rounded-2xl bg-red-500/[0.06] px-3.5 py-2.5 dark:bg-red-500/10">
          <p className="text-[12px] text-red-600 leading-relaxed dark:text-red-400">
            删除失败：{deleteError.message}
          </p>
          <button
            type="button"
            className="shrink-0 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
            onClick={dismissDeleteError}
          >
            知道了
          </button>
        </div>
      ) : null}

      {loading ? (
        <div className="mt-4">
          <StateLoading rows={5} />
        </div>
      ) : null}

      {state.phase === "error" ? (
        <div className="mt-4">
          <StateError error={state.error} onRetry={refresh} />
        </div>
      ) : null}

      {state.phase === "ready" ? (
        <div className={cn("mt-4")}>
          <DocumentTable
            documents={state.documents}
            deletingId={deletingId}
            onDelete={(item) => {
              void remove(item.document_id)
            }}
          />
        </div>
      ) : null}
    </div>
  )
}
