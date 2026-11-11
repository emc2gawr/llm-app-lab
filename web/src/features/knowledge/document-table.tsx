/**
 * 知识库文档列表。
 *
 * 七列对应"这份文档是什么、有多大、能不能被检索到"：名称 / 入库时间 /
 * 类型 / 大小 / 页数 / 切片数 / 状态。
 *
 * ## 为什么这里用 `ui/table` 而不是 ReUI 的 `data-grid`
 *
 * 查过 ReUI 的 `data-grid`（TanStack Table v9 封装），结论是不换：
 *
 * 1. 它自己的 API 文档 `whenNotToUse` 头一条就是「短静态列表、不需要排序
 *    分页 → 用 `table`，不要用 `data-grid`」。这一页现在是 22 份文档、八列、
 *    无排序无分页，正好落在那句里。
 * 2. 成本高且不是一次性的：它要拉 `@base-ui/react`（10.4 MB）、
 *    `@dnd-kit/*`（1.4 MB）、`@tanstack/react-table` v9、`react-virtual`
 *    共 8 个包，带 12 个源文件（416 KB），还额外要求装 `ui/popover.tsx`。
 * 3. 最要命的一条：它的 `registryDependencies` 强制装 `@reui/badge`，而那个
 *    Badge 的配色依赖 `--success` / `--warning` / `--info` / `--invert` /
 *    `--focus` 五个 token —— 实测本项目 `index.css` 里这些 token 一个都没有，
 *    而它又在禁止修改的清单里。装上之后状态徽章会是透明底或黑字，属于
 *    「看着装上了、其实在说假话」的问题。
 *
 * 反过来说，**该用库的地方这次确实用了**：删除确认从行内二次确认换成了
 * `AlertDialog`（ReUI skill 的硬规则：destructive confirms 用 `AlertDialog`；
 * anti-pattern #7 也明确禁止手写遮罩层），状态列从裸色值换成了 `Badge` 的
 * variant（anti-pattern #3：状态不该用 raw palette）。两者都是零新增依赖 ——
 * `AlertDialog` 来自项目已有的 `radix-ui` 包。
 *
 * ## 一个刻意的取舍：确认对话框里写清"不删磁盘文件"
 *
 * 用户明确要求删除不碰磁盘原文件（m01798）。这个语义如果只写在代码注释里，
 * 用户点"确认删除"时会默认"文件也没了"，之后去找文件找不到就会怀疑是 bug。
 * 所以那句话直接进了对话框正文。
 */

import { Loader2Icon, Trash2Icon } from "lucide-react"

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
import { Badge } from "@/components/ui/badge"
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

/** `created_at` 是 ISO 串，列表里显示到分钟就够（同一秒入库的很少见）。 */
function formatUploadedAt(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return "—"
  }
  // 用本地时间而不是 UTC：用户在哪个时区看，就以那个时区为准。
  // `toLocaleString` 的 `zh-CN` 给 `2026/11/10 16:24`，比分两列紧凑。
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
 * 状态对应的文案与 Badge variant。
 *
 * 库里现在 22 份全是 `indexed`，但 `documents.status` 的取值域是
 * `pending / parsing / parsed / indexed / failed`（`db/models.py:64`）——
 * 解析中途的文档也会出现在列表里，直接显示英文枚举值等于把内部状态漏给用户。
 *
 * 用 variant 而不是 `text-amber-600` 这类裸色值：状态是语义，不是配色。
 * 本项目只装了 shadcn 的 Badge（没有 ReUI 那套 success/warning token，
 * 理由见文件头），所以这里只能落到 `secondary / outline / destructive` 三个
 * 中性档位 —— 「能看出在跑、能看出失败」是底线，多一档颜色不值得为它改
 * `index.css`（红线）。
 */
const STATUS_TEXT: Record<
  string,
  { label: string; variant: "secondary" | "outline" | "destructive" }
> = {
  indexed: { label: "已入库", variant: "secondary" },
  parsing: { label: "解析中", variant: "outline" },
  parsed: { label: "待向量化", variant: "outline" },
  pending: { label: "排队中", variant: "outline" },
  failed: { label: "失败", variant: "destructive" },
}

function statusOf(status: string): {
  label: string
  variant: "secondary" | "outline" | "destructive"
} {
  // 认不出的状态原样显示，而不是统一显示「未知」：将来后端加了新状态，
  // 这一行至少能让人看到它叫什么，而不是把问题藏起来。
  return STATUS_TEXT[status] ?? { label: status, variant: "outline" }
}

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
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="min-w-[16rem]">名称</TableHead>
            <TableHead className="w-[10.5rem]">上传时间</TableHead>
            <TableHead className="w-[4.5rem]">类型</TableHead>
            <TableHead className="w-[5.5rem] text-right">大小</TableHead>
            <TableHead className="w-[4.5rem] text-right">页数</TableHead>
            <TableHead className="w-[5rem] text-right">切片数</TableHead>
            <TableHead className="w-[6rem]">状态</TableHead>
            <TableHead className="w-[6rem] text-right">操作</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {documents.map((item) => {
            const status = statusOf(item.status)
            const deleting = deletingId === item.document_id

            return (
              <TableRow key={item.document_id}>
                <TableCell className="max-w-0">
                  {/* `title` 给完整名：列宽有限，长文件名会被截断，
                      而"到底是哪一份"必须能查到。 */}
                  <span
                    className="block truncate font-mono text-xs"
                    title={item.filename}
                  >
                    {item.display_name}
                  </span>
                </TableCell>
                <TableCell className="text-xs tabular-nums">
                  {formatUploadedAt(item.created_at)}
                </TableCell>
                <TableCell>
                  <Badge variant="outline" className="font-mono text-xs">
                    {item.suffix || "—"}
                  </Badge>
                </TableCell>
                <TableCell className="text-right text-xs tabular-nums">
                  {/* null = 原文件已不在磁盘上。显示 `—` 而不是 `0 B`：
                      0 B 是个"文件是空的"的断言，而这里只是"查不到"。 */}
                  {item.size_bytes === null ? "—" : formatBytes(item.size_bytes)}
                </TableCell>
                <TableCell className="text-right text-xs tabular-nums">
                  {formatInt(item.page_count)}
                </TableCell>
                <TableCell className="text-right text-xs tabular-nums">
                  {formatInt(item.chunk_count)}
                </TableCell>
                <TableCell>
                  <Badge variant={status.variant} className="text-xs">
                    {status.label}
                  </Badge>
                </TableCell>
                <TableCell className="text-right">
                  <AlertDialog>
                    <AlertDialogTrigger asChild>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="text-muted-foreground hover:text-destructive"
                        disabled={deletingId !== null}
                      >
                        {deleting ? (
                          <Loader2Icon className="animate-spin" />
                        ) : (
                          <Trash2Icon />
                        )}
                        删除
                      </Button>
                    </AlertDialogTrigger>
                    <AlertDialogContent size="sm">
                      <AlertDialogHeader>
                        <AlertDialogTitle>
                          从知识库移除这份文档？
                        </AlertDialogTitle>
                        <AlertDialogDescription>
                          「{item.display_name}」连同{" "}
                          {formatInt(item.chunk_count)} 个切片会一起删掉，
                          之后检索不会再命中它。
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
