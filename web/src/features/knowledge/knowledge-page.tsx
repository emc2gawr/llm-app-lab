/**
 * 知识库页：上传 + 列表 + 删除。
 *
 * 2026-11-12 从检索页拆出来。原来语料管理只有"往上传"这一个方向 ——
 * 传错一份文件、或者想清掉过期语料，只能去数据库里 `DELETE`。
 * 这一页把三件事放在一起：**往里加**（上传）、**看有什么**（列表）、
 * **拿掉**（删除）。
 *
 * ## 2026-11-15：改成窄列，并去掉两层容器
 *
 * 三件事仍然是这三件，变的是排版：
 *
 * - **窄列居中（52rem）**。这一页的主体是一张只有六列的表和一块投放区，
 *   它们都是"读起来的东西"而不是"展开的东西"。窗口拉宽到 2000px 时，
 *   通栏的表格会把每一行拉成一条细细的长线，眼睛从文件名移到状态要横向
 *   扫过半个屏幕。52rem 是这类单列表格的舒适宽度上限。
 * - **去掉「已入库文档」那层 Panel**。上传区的虚线和表格那一圈边框已经
 *   各自说明了"这是一件独立的东西"，中间再套一层带标题的白底 Panel，
 *   等于在一张纸上又贴了一张纸 —— 卡中卡。列表跟着投放区后面走，
 *   表格自己的表头就够当它的标题。
 * - **份数从 Panel 徽标搬到页首说明**。它原来挂在 Panel 的 actions 上，
 *   Panel 没了；而这个数字本来就是"这一页有什么"的一部分，和标题写在一起
 *   比挂在某个容器角上更自然。
 *
 * 上传和列表仍然在同一屏、同一条窄列里：它们的因果最短 —— 传完立刻要看到
 * 它出现在下面。分到两屏就要用户自己来回看，而"我刚传的那份到底进没进去"
 * 是这里唯一的问题。
 */

import { useCallback } from "react"
import { RefreshCwIcon } from "lucide-react"

import { PageHeader } from "@/components/page-header"
import { StateError, StateLoading } from "@/components/state"
import { DocumentTable } from "@/features/knowledge/document-table"
import { useDocuments } from "@/features/knowledge/use-documents"
import { UploadSection } from "@/features/rag/upload-section"
import { formatInt } from "@/lib/format"
import { cn } from "cn"

/** 页首的次级动作：与投放区里的「重选/清空」同一套手感（11px 药丸）。 */
const headerAction =
  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-[11px] font-medium text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50"

export function KnowledgePage() {
  const { state, deletingId, deleteError, refresh, remove, dismissDeleteError } =
    useDocuments()

  // 上传成功后刷新列表。`refresh` 已经 `useCallback` 过、身份稳定，
  // 所以这里不需要再包一层，直接传下去即可。
  const handleUploaded = useCallback(() => {
    refresh()
  }, [refresh])

  const loading = state.phase === "loading"
  // 份数只在 ready 时是真话：loading 时还没有数据，error 时上一份数据也可能
  // 已经过期。`undefined` 让 description 消失，而不是显示一个会骗人的数字。
  const description =
    state.phase === "ready"
      ? `${formatInt(state.total)} 份文档，入库后可被检索与问答命中`
      : "上传语料，管理已入库的文档"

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
        // 删除失败单独一条，不整块替换列表：列表本身还是好的，只是这一次
        // 操作没成。用整块错误会让用户以为整个知识库读不出来了。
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
