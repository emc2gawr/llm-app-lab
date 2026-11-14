/**
 * 知识库文档列表。
 *
 * 表回答"这份文档是什么、能不能被检索到"：文档 / 状态 / 分块 / 大小 /
 * 入库时间 / 操作。
 *
 * ## 为什么列从八列收到六列
 *
 * 这一页现在是 52rem 的窄列（`knowledge-page.tsx`），宽表和窄列不能同时
 * 成立：八列挤在 832px 里，每列都只剩一个字宽。所以按控制台的常规做法
 * 折列 —— 分块/大小在 `sm` 以下、入库时间在 `md` 以下折进文件名下面那一行
 * （`font-mono text-[11px] tabular-nums`），宽屏再展开。
 *
 * 「类型」和「页数」两列**没有丢信息**，只是换了位置：类型在文件名 `title`
 * 里（`display_name` 本身就带后缀），页数进了折叠行与 `title`。它们本来就是
 * "顺带看一眼"的信息，不该各占一列。
 *
 * ## 为什么这里用 `ui/table` 而不是 ReUI 的 `data-grid`
 *
 * 查过 ReUI 的 `data-grid`（TanStack Table 封装），结论是不换：
 *
 * 1. 它自己的 API 文档 `whenNotToUse` 头一条就是「短静态列表、不需要排序
 *    分页 → 用 `table`，不要用 `data-grid`」。这一页现在是 22 份文档、
 *    无排序无分页，正好落在那句里。
 * 2. 成本高且不是一次性的：它要拉 `@base-ui/react`、`@dnd-kit/*`、
 *    `@tanstack/react-table`、`react-virtual` 共 8 个包，带 12 个源文件，
 *    还额外要求装 `ui/popover.tsx`。
 * 3. 最要紧的一条：它的 `registryDependencies` 强制装 `@reui/badge`，而那个
 *    Badge 的配色依赖 `--success` / `--warning` / `--info` / `--invert` /
 *    `--focus` 五个 token —— 本项目 `index.css` 里这些 token 一个都没有，
 *    而它们在禁止修改的清单里。装上之后状态徽章会是透明底或黑字，属于
 *    「看着装上了、其实在说假话」的问题。
 *
 * 状态列用 chip 的淡底 + 同色系文字（与设计稿的 `chip-ok` / `chip-live` /
 * `chip-bad` / `chip-neutral` 同一套配方）：底色只到 6~8% 透明度，扫一眼能
 * 分出色系，但整列仍然是"一片浅灰"，不会比文件名更响。
 *
 * ## 一个刻意的取舍：确认对话框里写清"不删磁盘文件"
 *
 * 删除不碰磁盘原文件。这个语义如果只写在代码注释里，用户点"确认删除"时
 * 会默认"文件也没了"，之后去找文件找不到就会怀疑是 bug。所以那句话
 * 直接进了对话框正文。
 */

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

/** 完整时间：列表里省掉的年份在这里补回来。 */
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

/**
 * 状态 → 文案 + 色调。
 *
 * 库里现在 22 份全是 `indexed`，但 `documents.status` 的取值域是
 * `pending / parsing / parsed / indexed / failed` —— 解析中途的文档也会
 * 出现在列表里，直接显示英文枚举值等于把内部状态漏给用户。
 *
 * 认不出的状态原样显示，而不是统一显示「未知」：将来后端加了新状态，
 * 这一行至少能让人看到它叫什么，而不是把问题藏起来。
 */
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

/** 状态 chip 的四档配色：淡底 + 同色系文字，与设计稿的 chip 同一套配方。 */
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

/**
 * 列宽与对齐。
 *
 * 字号、字色、行悬停、行分隔线全部由 `ui/table` 统一给（表头 11px 弱化、
 * 单元格 13px、行 hover 前景 3%、`border-b border-border/60`），这里只声明
 * 这一页真正独有的东西：哪些列在窄屏折起来、数字列右对齐。
 * 本地再写一遍边框会和基元打架（实测圆角容器的行 hover 会被切成方角）。
 */
const numericCell = "text-right tabular-nums"

/** 窄屏折叠的列：表头与单元格共用同一串断点，避免两处写歪。 */
const hideBelowSm = "hidden sm:table-cell"
const hideBelowMd = "hidden md:table-cell"

export function DocumentTable({
  documents,
  deletingId,
  onDelete,
}: {
  documents: DocumentListItem[]
  /** 正在删的那份；同一次只允许一个删除在飞，避免连点造成两条并发请求。 */
  deletingId: string | null
  onDelete: (item: DocumentListItem) => void
}) {
  if (documents.length === 0) {
    return (
      <StateEmpty
        title="知识库还是空的"
        description="先上传一份文档：PDF / DOCX / PPTX / 图片都可以，最大 20 MB。"
      />
    )
  }

  return (
    // `overflow-hidden` + 圆角 + 一圈细边框：整张表是一张"纸"，
    // 行悬停底色被圆角裁掉，不会在四角露出方角。内层 `Table` 自带的
    // `overflow-x-auto` 负责窄屏横向滚动，两层互不干扰。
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
            // 窄屏折叠行：只在这几列被藏起来的宽度下出现（`sm:hidden`），
            // 所以宽屏不会重复显示同一组数字。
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
                  // null = 原文件已不在磁盘上。显示 `—` 而不是 `0 B`：
                  // 0 B 是个"文件是空的"的断言，而这里只是"查不到"。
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
                        // 图标按钮没有可见文字，可访问名必须显式给 ——
                        // 否则读屏会把这一列读成一串"按钮"。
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
                          个切片会一起删掉，之后检索不会再命中它。
                          <br />
                          磁盘上的原文件
                          <span className="font-medium text-foreground">
                            不会
                          </span>
                          被删除 —— 删除的语义是「从知识库里摘掉」，不是「销毁原件」。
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
