/**
 * 知识库页：上传 + 列表 + 删除。
 *
 * 2026-11-12 从检索页拆出来。原来语料管理只有"往上传"这一个方向 ——
 * 传错一份文件、或者想清掉过期语料，只能去数据库里 `DELETE`。
 * 这一页把三件事放在一起：**往里加**（上传）、**看有什么**（列表）、
 * **拿掉**（删除）。
 *
 * 为什么上传和列表在同一个 Panel 而不是两块：
 * 它们的因果最短 —— 传完立刻要看到它出现在列表里。分两块就要用户自己在
 * 上下两块之间来回看，而"我刚传的那份到底进没进去"是这里唯一的问题。
 *
 * 检索页顶部保留一行「当前库里 N 份文档 · 去知识库管理」：
 * 检索的前提是库里有东西，把入口留在原地比让人自己去侧栏找更省事。
 */

import { useCallback } from "react"
import { RefreshCwIcon } from "lucide-react"

import { PageHeader } from "@/components/page-header"
import { Panel, PanelBody } from "@/components/panel"
import { StateError, StateLoading } from "@/components/state"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { DocumentTable } from "@/features/knowledge/document-table"
import { useDocuments } from "@/features/knowledge/use-documents"
import { UploadSection } from "@/features/rag/upload-section"
import { formatInt } from "@/lib/format"

export function KnowledgePage() {
  const { state, deletingId, deleteError, refresh, remove, dismissDeleteError } =
    useDocuments()

  // 上传成功后刷新列表。`refresh` 已经 `useCallback` 过、身份稳定，
  // 所以这里不需要再包一层，直接传下去即可。
  const handleUploaded = useCallback(() => {
    refresh()
  }, [refresh])

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="知识库"
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={refresh}
            disabled={state.phase === "loading"}
          >
            <RefreshCwIcon />
            刷新
          </Button>
        }
      />

      <UploadSection onUploaded={handleUploaded} />

      <Panel
        title="已入库文档"
        actions={
          state.phase === "ready" ? (
            <Badge variant="outline" className="tabular-nums">
              {formatInt(state.total)} 份
            </Badge>
          ) : null
        }
      >
        <PanelBody>
          {deleteError ? (
            // 删除失败单独一条，不用 StateError 整块替换列表：
            // 列表本身还是好的，只是这一次操作没成。用整块错误会让
            // 用户以为整个知识库读不出来了。
            <div className="flex items-start justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2">
              <p className="text-destructive text-xs">
                删除失败：{deleteError.message}
              </p>
              <button
                type="button"
                className="shrink-0 text-muted-foreground text-xs transition-colors hover:text-foreground"
                onClick={dismissDeleteError}
              >
                知道了
              </button>
            </div>
          ) : null}

          {state.phase === "loading" ? <StateLoading rows={5} /> : null}

          {state.phase === "error" ? (
            <StateError error={state.error} onRetry={refresh} />
          ) : null}

          {state.phase === "ready" ? (
            <DocumentTable
              documents={state.documents}
              deletingId={deletingId}
              onDelete={(item) => {
                void remove(item.document_id)
              }}
            />
          ) : null}
        </PanelBody>
      </Panel>
    </div>
  )
}
