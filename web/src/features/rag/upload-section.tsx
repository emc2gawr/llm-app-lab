/**
 * ① 上传文档区块。
 *
 * 展示 `DocumentOut` 的**全部字段**，因为其中最不起眼的三个恰好说明了
 * 后端做对的事：
 * - `created`：201 新建 vs 200 内容哈希幂等命中；
 * - `embedded_count` / `reused_count`：两层向量缓存各自命中多少；
 * - `status: "skipped"`：同一内容重复上传不算错误，只是没再写一遍。
 *
 * ## 为什么这一块不再是 Panel
 *
 * 它原来是「上传文档」Panel 里套一个虚线投放区 —— 卡中卡：外面那圈细边框
 * 和里面那圈虚线说的是同一件事，还多出一行标题占地方。现在虚线框自己就是
 * 这一块的容器，页面上只有它一个边界。代价是没有了「上传文档」这四个字，
 * 换来的是它长得就像"文件可以掉进来"的地方 —— 这一块唯一要传达的事。
 *
 * 拖拽与点击仍然走同一条路径（`pickFile`）：两套入口各自组装 File 对象是
 * 这类组件最常见的分叉 bug（拖拽进来的文件绕过预检、绕过 reset）。
 */

import { useEffect, useRef, useState } from "react"
import {
  CircleCheckIcon,
  FileUpIcon,
  RefreshCwIcon,
  Trash2Icon,
  UploadIcon,
} from "lucide-react"

import { inkButton } from "@/components/assistant-ui/elements/surfaces"
import { StateError } from "@/components/state"
import { Badge } from "@/components/ui/badge"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import type { DocumentOut } from "@/lib/api"
import { formatBytes, formatInt, formatMs } from "@/lib/format"
import { useUpload } from "@/features/rag/use-rag"
import { cn } from "cn"

/** 后端 `MAX_UPLOAD_BYTES = 20MB`（`src/lab/rag/upload.py:26`）。 */
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024

/** 老页面 `#rag-file` 的 accept 列表，逐字保留。 */
const ACCEPT = ".pdf,.docx,.pptx,.png,.jpg,.jpeg,.webp,.bmp"

/** 本地预检：能提前拦的就不必等后端回 413。 */
function preflight(file: File): string | null {
  if (file.size > MAX_UPLOAD_BYTES) {
    return `文件 ${formatBytes(file.size)}，超过上限 ${formatBytes(MAX_UPLOAD_BYTES)}`
  }
  if (file.size === 0) {
    return "文件是空的（0 字节）"
  }
  return null
}

/** 投放区里那行说明文字下的次级按钮：下划线、无底色，读起来是正文的一部分。 */
const inlineLink =
  "rounded-sm font-medium underline decoration-border underline-offset-2 transition-colors duration-200 hover:decoration-foreground motion-reduce:transition-none"

/** 投放区右侧的次级动作（重选 / 清空）。 */
const quietAction =
  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-[11px] font-medium text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50"

export function UploadSection({
  onUploaded,
}: {
  /**
   * 入库成功后回调，参数是后端给的 `DocumentOut`。
   *
   * 知识库页用它刷新列表 —— 传完文档立刻要看到它出现在下面的表里，
   * 否则用户会觉得"传了但没进去"，然后开始怀疑上传本身。
   *
   * 可选：不传时这个组件就是一个纯上传框。
   */
  onUploaded?: (result: DocumentOut) => void
}) {
  const { state, history, upload, reset } = useUpload()
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [picked, setPicked] = useState<File | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)
  // 只是"鼠标正在文件上方"这个视觉状态，不参与任何提交逻辑。
  const [dragging, setDragging] = useState(false)
  // 已经把哪一次成功结果报给上层了。上层拿它去刷新列表，而刷新会重渲染
  // 这一层、并给 `onUploaded` 一个新身份 —— 不做这个去重就是无限循环：
  // 刷新 → 重渲染 → effect 再跑 → 再刷新。
  const reportedRef = useRef<string | null>(null)

  const uploading = state.phase === "uploading"

  // 上传成功后回调一次。不写在 `handleUpload` 里是因为 `upload()` 是 hook 里的
  // 异步动作、结果通过 `state` 回来，能观测到"完成"的只有状态跃迁。
  useEffect(() => {
    if (state.phase !== "done") {
      return
    }
    // 按 document_id + created 去重：同一份内容再传一次时 `document_id` 相同，
    // 但那次也是用户真实动作（`created=false`、`status=skipped`），该报。
    const key = `${state.result.document_id}:${String(state.result.created)}`
    if (reportedRef.current === key) {
      return
    }
    reportedRef.current = key
    onUploaded?.(state.result)
  }, [state, onUploaded])

  /** 选中一个文件的唯一入口 —— 点击选择与拖拽落盘走同一条路径。 */
  function pickFile(file: File | null) {
    setPicked(file)
    setLocalError(file ? preflight(file) : null)
    reset()
  }

  // 高亮状态的兜底清理。把文件拖出浏览器窗口再松手时，这个元素上
  // 既不会收到 `drop` 也不会收到 `dragleave`，高亮会一直留着 ——
  // 窗口级的 `dragend`（拖拽动作结束，无论在哪结束）和 `blur`
  // （焦点离开窗口，比如拖到别的应用上松手）能兜住这两种情况。
  // 只在需要时挂监听，避免长期占着 window。
  useEffect(() => {
    if (!dragging) {
      return
    }
    const clear = () => {
      setDragging(false)
    }
    window.addEventListener("dragend", clear)
    window.addEventListener("drop", clear)
    window.addEventListener("blur", clear)
    return () => {
      window.removeEventListener("dragend", clear)
      window.removeEventListener("drop", clear)
      window.removeEventListener("blur", clear)
    }
  }, [dragging])

  function handlePick(event: React.ChangeEvent<HTMLInputElement>) {
    pickFile(event.target.files?.[0] ?? null)
  }

  function handleDragOver(event: React.DragEvent<HTMLDivElement>) {
    if (uploading) {
      return
    }
    event.preventDefault()
    setDragging(true)
  }

  function handleDragLeave(event: React.DragEvent<HTMLDivElement>) {
    // 从子元素移到父元素也会触发 leave，用 relatedTarget 判断是不是真出去了。
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) {
      return
    }
    setDragging(false)
  }

  function handleDrop(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setDragging(false)
    if (uploading) {
      return
    }
    pickFile(event.dataTransfer.files?.[0] ?? null)
  }

  function handleUpload() {
    if (!picked || localError || uploading) {
      return
    }
    void upload(picked)
  }

  function handleClear() {
    setPicked(null)
    setLocalError(null)
    reset()
    if (inputRef.current) {
      inputRef.current.value = ""
    }
  }

  function openPicker() {
    inputRef.current?.click()
  }

  // 动作组渲染两次（宽屏在右侧、窄屏在说明下方），所以只在这里装配一次：
  // 两处各写一遍必然有一处忘记跟改（尤其是 disabled 条件）。
  const actions = (
    <>
      {picked ? (
        <>
          <button
            type="button"
            className={cn(quietAction, "sm:px-2")}
            onClick={openPicker}
            disabled={uploading}
          >
            <FileUpIcon className="size-3.5" />
            重选
          </button>
          <button
            type="button"
            className={cn(
              inkButton,
              "h-7 gap-1.5 rounded-full px-3 text-[11px] font-medium disabled:pointer-events-none disabled:opacity-50"
            )}
            onClick={handleUpload}
            disabled={Boolean(localError) || uploading}
          >
            {uploading ? <Spinner className="size-3.5" /> : <UploadIcon className="size-3.5" />}
            {uploading ? "上传中" : "上传并入库"}
          </button>
          <button
            type="button"
            className={quietAction}
            onClick={handleClear}
            disabled={uploading}
            aria-label="清空所选文件"
            title="清空"
          >
            <Trash2Icon className="size-3.5" />
          </button>
        </>
      ) : (
        <button
          type="button"
          className={cn(quietAction, "hidden sm:inline-flex")}
          onClick={openPicker}
          disabled={uploading}
        >
          <FileUpIcon className="size-3.5" />
          上传
        </button>
      )}
    </>
  )

  return (
    <div className="flex flex-col gap-3">
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        onChange={handlePick}
        className="sr-only"
        aria-label="选择要入库的文件"
      />

      {/* 投放区是这一页的视觉锚点：虚线、大圆角、几乎看不出的底色。
          拖拽经过时底色加深、描边变实 —— 这是唯一一处允许"整块上色"
          的交互反馈，因为它要回答"我可以松手了吗"。 */}
      <div
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={cn(
          "flex items-start gap-3 rounded-2xl border border-dashed px-5 py-4 transition-colors duration-200 motion-reduce:transition-none sm:items-center sm:gap-4",
          dragging
            ? "border-border bg-foreground/[0.06] dark:border-foreground/25"
            : "border-border/70 bg-foreground/[0.02] hover:border-border hover:bg-foreground/[0.04] dark:border-border"
        )}
      >
        <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-foreground/[0.05] text-muted-foreground dark:bg-foreground/[0.06]">
          <FileUpIcon className="size-4" />
        </div>

        <div className="min-w-0 flex-1">
          {picked ? (
            <div className="flex min-w-0 items-baseline gap-2">
              <span
                className="truncate font-mono text-[12px]"
                title={picked.name}
              >
                {picked.name}
              </span>
              <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">
                {formatBytes(picked.size)}
              </span>
            </div>
          ) : (
            <p className="text-[13px] leading-relaxed">
              把文件拖到这里，或者{" "}
              <button
                type="button"
                className={inlineLink}
                onClick={openPicker}
                disabled={uploading}
              >
                选一个文件
              </button>
            </p>
          )}
          <p className="mt-1 text-[11px] text-muted-foreground leading-relaxed">
            支持 PDF / DOCX / PPTX / 图片，单份上限{" "}
            {formatBytes(MAX_UPLOAD_BYTES)}
          </p>

          {/* 窄屏：动作组没有右侧的那块空间，落在说明下面。
              宽屏由外面那组负责，两边不重复显示（`sm:hidden` / `hidden sm:flex`）。 */}
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5 sm:hidden">
            {actions}
          </div>
        </div>

        <div className="hidden shrink-0 items-center gap-1 sm:flex">
          {actions}
        </div>
      </div>

      {localError ? (
        <p className="text-[12px] text-red-600 leading-relaxed dark:text-red-400">
          {localError}
        </p>
      ) : null}

      {uploading ? (
        <div className="flex flex-col gap-1.5" aria-busy="true">
          <Skeleton className="h-9 w-full" />
          <p className="text-[11px] text-muted-foreground">
            正在解析并切分 {state.filename}…
          </p>
        </div>
      ) : null}

      {state.phase === "error" ? (
        <StateError
          error={state.error}
          onRetry={picked && !localError ? handleUpload : undefined}
        />
      ) : null}

      {state.phase === "done" ? <UploadResult result={state.result} /> : null}

      {history.length > 1 ? <UploadHistory rows={history.slice(1)} /> : null}
    </div>
  )
}

/** 入库结果。用 dl 而不是表格：字段名长短不一，表格会拉出无意义的列宽。 */
function UploadResult({ result }: { result: DocumentOut }) {
  const skipped = result.status === "skipped"

  return (
    // 不套 `rounded-lg border bg-muted/40`：那是"卡中卡"。改用一条细分割线
    // 把它和上面的投放区分开 —— 同一块地方，一件事结束了、另一件事开始了。
    <div className="flex flex-col gap-2.5 border-border/60 border-t pt-3">
      <div className="flex flex-wrap items-center gap-2">
        {skipped ? (
          <Badge variant="outline" className="gap-1">
            <RefreshCwIcon />
            已存在
          </Badge>
        ) : (
          <Badge variant="secondary" className="gap-1">
            <CircleCheckIcon />
            已入库
          </Badge>
        )}
        <Badge variant="outline">{result.doc_type}</Badge>
        <span
          className="min-w-0 truncate font-mono text-[12px] text-muted-foreground"
          title={result.filename}
        >
          {result.filename}
        </span>
      </div>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-[12px] sm:grid-cols-3">
        <Row label="页数" value={formatInt(result.page_count)} />
        <Row label="切片数" value={formatInt(result.chunk_count)} />
        <Row label="新算向量" value={formatInt(result.embedded_count)} />
        <Row label="复用向量" value={formatInt(result.reused_count)} />
        <Row label="耗时" value={formatMs(result.took_ms)} />
      </dl>

      {skipped ? (
        <p className="text-[11px] text-muted-foreground leading-relaxed">
          内容与已有文档一致，未重复入库
        </p>
      ) : null}
    </div>
  )
}

function Row({
  label,
  value,
  mono,
}: {
  label: string
  value: string
  mono?: boolean
}) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd
        className={cn("truncate", mono ? "font-mono" : "tabular-nums")}
        title={value}
      >
        {value}
      </dd>
    </div>
  )
}

/** 本次会话内前几份文档的对照，用来体现"同文件再传 created 变 false"。 */
function UploadHistory({ rows }: { rows: DocumentOut[] }) {
  return (
    <div className="flex flex-col gap-2 border-border/60 border-t pt-3">
      <div className="font-mono text-[11px] tracking-tight text-muted-foreground uppercase">
        本次会话已上传 · {formatInt(rows.length)} 个
      </div>
      {/* 平铺行 + 分隔线，而不是每行一个小卡片：历史上传是参考信息，
          一排带边框的块会把它抬到和投放区同一个视觉层级。 */}
      <div className="flex flex-col divide-y divide-border/60">
        {rows.map((row, index) => (
          <div
            key={`${row.document_id}-${index}`}
            className="flex min-w-0 items-center gap-2 py-1.5"
          >
            <span className="truncate font-mono text-[12px]" title={row.filename}>
              {row.filename}
            </span>
            <Badge variant="outline">{row.created ? "新建" : "已存在"}</Badge>
            <span className="ml-auto shrink-0 text-[11px] text-muted-foreground tabular-nums">
              {formatInt(row.chunk_count)} 片
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
