/**
 * ① 上传文档区块。
 *
 * 展示 `DocumentOut` 的**全部字段**（交接文档 §8.5 明确要求），
 * 因为其中最不起眼的三个恰好说明了后端做对的事：
 * - `created`：201 新建 vs 200 内容哈希幂等命中；
 * - `embedded_count` / `reused_count`：两层向量缓存各自命中多少；
 * - `status: "skipped"`：同一内容重复上传不算错误，只是没再写一遍。
 */

import { useEffect, useRef, useState } from "react"
import {
  CircleCheckIcon,
  FileUpIcon,
  RefreshCwIcon,
  Trash2Icon,
  UploadIcon,
} from "lucide-react"

import { Panel, PanelBody } from "@/components/panel"
import { StateError } from "@/components/state"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import type { DocumentOut } from "@/lib/api"
import { formatBytes, formatInt, formatMs } from "@/lib/format"
import { useUpload } from "@/features/rag/use-rag"

/** 后端 `MAX_UPLOAD_BYTES = 20MB`（`src/lab/rag/upload.py:26`）。 */
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024

/** 老页面 `#rag-file` 的 accept 列表，逐字保留。 */
const ACCEPT =
  ".pdf,.docx,.pptx,.png,.jpg,.jpeg,.webp,.bmp"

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

  function handlePick(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0] ?? null
    setPicked(file)
    setLocalError(file ? preflight(file) : null)
    reset()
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

  return (
    <Panel
      title="上传文档"
      actions={
        history.length > 0 ? (
          <Badge variant="outline" className="tabular-nums">
            本次 {formatInt(history.length)} 个
          </Badge>
        ) : null
      }
    >
      <PanelBody>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          onChange={handlePick}
          className="sr-only"
          aria-label="选择要入库的文件"
        />

        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => inputRef.current?.click()}
            disabled={uploading}
          >
            <FileUpIcon />
            {picked ? "重新选择" : "选择文件"}
          </Button>
          <Button
            size="sm"
            onClick={handleUpload}
            disabled={!picked || Boolean(localError) || uploading}
          >
            {uploading ? <Spinner /> : <UploadIcon />}
            {uploading ? "上传中" : "上传并入库"}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleClear}
            disabled={uploading || (!picked && state.phase === "idle")}
          >
            <Trash2Icon />
            清空
          </Button>
        </div>

        {picked ? (
          <div className="flex min-w-0 items-center gap-2 text-xs">
            <span className="truncate font-mono">{picked.name}</span>
            <span className="shrink-0 text-muted-foreground tabular-nums">
              {formatBytes(picked.size)}
            </span>
          </div>
        ) : (
          <p className="text-muted-foreground text-xs">
            PDF / DOCX / PPTX / 图片，最大 {formatBytes(MAX_UPLOAD_BYTES)}
          </p>
        )}

        {localError ? (
          <p className="text-destructive text-xs">{localError}</p>
        ) : null}

        {uploading ? (
          <div className="flex flex-col gap-1.5" aria-busy="true">
            <Skeleton className="h-9 w-full" />
            <p className="text-muted-foreground text-xs">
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
      </PanelBody>
    </Panel>
  )
}

/** 入库结果。用 dl 而不是表格：字段名长短不一，表格会拉出无意义的列宽。 */
function UploadResult({ result }: { result: DocumentOut }) {
  const skipped = result.status === "skipped"

  return (
    <div className="flex flex-col gap-2 rounded-lg border bg-muted/40 p-3">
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
          className="min-w-0 truncate text-muted-foreground text-xs"
          title={result.filename}
        >
          {result.filename}
        </span>
      </div>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-3">
        <Row label="页数" value={formatInt(result.page_count)} />
        <Row label="切片数" value={formatInt(result.chunk_count)} />
        <Row label="新算向量" value={formatInt(result.embedded_count)} />
        <Row label="复用向量" value={formatInt(result.reused_count)} />
        <Row label="耗时" value={formatMs(result.took_ms)} />
      </dl>

      {skipped ? (
        <p className="text-muted-foreground text-xs">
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
        className={
          mono
            ? "truncate font-mono text-xs"
            : "truncate tabular-nums"
        }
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
    <div className="flex flex-col gap-1.5">
      <div className="text-muted-foreground text-xs">本次会话已上传</div>
      {rows.map((row, index) => (
        <div
          key={`${row.document_id}-${index}`}
          className="flex min-w-0 items-center gap-2 text-xs"
        >
          <span className="truncate font-mono" title={row.filename}>
            {row.filename}
          </span>
          <Badge variant="outline">{row.created ? "新建" : "已存在"}</Badge>
          <span className="ml-auto shrink-0 text-muted-foreground tabular-nums">
            {formatInt(row.chunk_count)} 片
          </span>
        </div>
      ))}
    </div>
  )
}
