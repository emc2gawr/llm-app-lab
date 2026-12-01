/** 知识库文档列表；删除只移除索引，不动磁盘原文件。 */

import { FileTextIcon, Loader2Icon, Trash2Icon } from "lucide-react"

import { StateEmpty } from "@/components/state"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import type { DocumentListItem } from "@/lib/api"
import { formatBytes, formatInt } from "@/lib/format"
import { cn } from "cn"

const pad2 = (part: number) => String(part).padStart(2, "0")

/** `created_at` 是 ISO 串，列表里只要"哪天几点"，年份挂在 `title` 上。 */
function formatUploadedAt(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return "—"
  }
  // 用本地时间而不是 UTC：用户在哪个时区看，就以那个时区为准。
  // 省略年份是为了列宽 —— 这一页的列很窄，`2026/11/13 09:41` 会顶到下一列。
  return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`
}

function formatUploadedAtFull(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return "—"
  }
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
}

/** `documents.status` 五档 → 文案；认不出的状态原样显示，不统一显示「未知」。 */
type StatusTone = "ok" | "live" | "neutral" | "bad"

const STATUS_TEXT: Record<string, { label: string; tone: StatusTone }> = {
  indexed: { label: "已入库", tone: "ok" },
  parsing: { label: "解析中", tone: "live" },
  parsed: { label: "待向量化", tone: "neutral" },
  pending: { label: "排队中", tone: "live" },
  failed: { label: "失败", tone: "bad" },
}

function statusOf(status: string): { label: string; tone: StatusTone } {
  return STATUS_TEXT[status] ?? { label: status, tone: "neutral" }
}

const STATUS_TONE_CLASS: Record<StatusTone, string> = {
  ok: "bg-emerald-500/[0.08] text-emerald-600 dark:text-emerald-400",
  live: "bg-blue-500/[0.08] text-blue-600 dark:text-blue-400",
  neutral: "bg-foreground/[0.06] text-muted-foreground",
  bad: "bg-red-500/[0.06] text-red-600 dark:text-red-400",
}

function StatusChip({ status }: { status: string }) {
  const { label, tone } = statusOf(status)
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-full px-2 text-[11px] whitespace-nowrap",
        STATUS_TONE_CLASS[tone]
      )}
    >
      {label}
    </span>
  )
}

const numericCell = "text-right tabular-nums"

/** 窄屏折叠的列：表头与单元格共用同一串断点。 */
const hideBelowSm = "hidden sm:table-cell"
const hideBelowMd = "hidden md:table-cell"

export function DocumentTable({
  documents,
  deletingId,
  onDelete,
}: {
  documents: DocumentListItem[]
/** 正在删的那份；同一次只允许一个删除在飞，避免连点并发。 */
  deletingId: string | null
  onDelete: (item: DocumentListItem) => void
}) {
  if (documents.length === 0) {
    return (
      <StateEmpty
        title="知识库还是空的"
        description="PDF / DOCX / PPTX / 图片，最大 20 MB"
      />
    )
  }

  return (
    <div className="overflow-hidden rounded-2xl border border-border/60 bg-background dark:bg-popover">
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead className="w-full px-4">文档</TableHead>
            <TableHead className="px-3">状态</TableHead>
            <TableHead className={cn("px-3 text-right", hideBelowSm)}>
              分块
            </TableHead>
            <TableHead className={cn("px-3 text-right", hideBelowSm)}>
              大小
            </TableHead>
            <TableHead className={cn("px-3", hideBelowMd)}>入库时间</TableHead>
            <TableHead className="px-4 text-right">操作</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {documents.map((item) => {
            const deleting = deletingId === item.document_id
            const sizeText =
              item.size_bytes === null ? "—" : formatBytes(item.size_bytes)
            const pages = formatInt(item.page_count)
            const chunks = formatInt(item.chunk_count)
            const uploadedAt = formatUploadedAt(item.created_at)
            const foldMeta = [
              `${pages} 页`,
              `${chunks} 块`,
              sizeText,
              uploadedAt,
            ].join(" · ")

            return (
              <TableRow key={item.document_id}>
                <TableCell className="max-w-0 px-4 py-2.5">
                  <div className="flex items-center gap-2">
                    <FileTextIcon className="size-3.5 shrink-0 text-muted-foreground" />
                    {/* `title` 给完整名与类型：列宽有限，长文件名会被截断，
                        而"到底是哪一份、什么格式、多少页"必须能查到。 */}
                    <span
                      className="truncate font-mono text-[12px]"
                      title={`${item.filename} · ${item.suffix || "—"} · ${pages} 页`}
                    >
                      {item.display_name}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate font-mono text-[11px] tabular-nums text-muted-foreground sm:hidden">
                    {foldMeta}
                  </p>
                </TableCell>
                <TableCell className="px-3 py-2.5 whitespace-nowrap">
                  <StatusChip status={item.status} />
                </TableCell>
                <TableCell
                  className={cn(
                    "px-3 py-2.5 font-mono text-[12px] whitespace-nowrap text-foreground/80",
                    numericCell,
                    hideBelowSm
                  )}
                >
                  {chunks}
                </TableCell>
                <TableCell
                  className={cn(
                    "px-3 py-2.5 font-mono text-[12px] whitespace-nowrap text-muted-foreground",
                    numericCell,
                    hideBelowSm
                  )}
                  // null = 原文件已不在磁盘上；显示 `—` 而不是 `0 B`，别把「查不到」说成「空文件」。
                  title={item.size_bytes === null ? "原文件不在磁盘上" : undefined}
                >
                  {sizeText}
                </TableCell>
                <TableCell
                  className={cn(
                    "px-3 py-2.5 font-mono text-[11px] tabular-nums whitespace-nowrap text-muted-foreground",
                    hideBelowMd
                  )}
                  title={formatUploadedAtFull(item.created_at)}
                >
                  {uploadedAt}
                </TableCell>
                <TableCell className="px-4 py-2.5 text-right">
                  <AlertDialog>
                    <AlertDialogTrigger asChild>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        className="text-muted-foreground hover:text-red-600 dark:hover:text-red-400"
                        disabled={deletingId !== null}
                        // 图标按钮无可见文字，可访问名必须显式给。
                        aria-label="删除"
                        title="删除"
                      >
                        {deleting ? (
                          <Loader2Icon className="animate-spin" />
                        ) : (
                          <Trash2Icon />
                        )}
                      </Button>
                    </AlertDialogTrigger>
                    <AlertDialogContent size="sm">
                      <AlertDialogHeader>
                        <AlertDialogTitle>
                          从知识库移除这份文档？
                        </AlertDialogTitle>
                        <AlertDialogDescription>
                          「{item.display_name}」连同 {formatInt(item.chunk_count)}{" "}
                          个切片会一起删掉。磁盘上的原文件
                          <span className="font-medium text-foreground">
                            不会
                          </span>
                          被删除。
                        </AlertDialogDescription>
                      </AlertDialogHeader>
                      <AlertDialogFooter>
                        <AlertDialogCancel size="sm">取消</AlertDialogCancel>
                        <AlertDialogAction
                          variant="destructive"
                          size="sm"
                          onClick={() => {
                            onDelete(item)
                          }}
                        >
                          确认删除
                        </AlertDialogAction>
                      </AlertDialogFooter>
                    </AlertDialogContent>
                  </AlertDialog>
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </div>
  )
}
