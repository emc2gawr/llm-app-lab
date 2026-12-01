/** 两张表：按模型 / 最近调用；窄屏按优先级隐藏次要列。 */

import { StateEmpty } from "@/components/state"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import type {
  BalanceOverview,
  ModelUsage,
  RecentUsage,
  UsageSnapshot,
} from "@/lib/api"
import { formatInt, formatMs, formatUnixTime } from "@/lib/format"

import { costText } from "@/features/usage/use-usage-data"

/** 路由 → 人话；后端新增的端点退化成原始路径。 */
const ROUTE_LABELS: Record<string, string> = {
  "/v1/chat/completions": "对话",
  "/v1/extract": "抽取",
  "/v1/search": "检索",
  "/v1/ask": "问答",
  "/v1/documents": "上传",
}

/** 明细表只列最近 20 条；请求 200 条是为了画曲线（后端默认 20）。 */
const RECENT_ROWS = 20

function routeLabel(route: string): string {
  return ROUTE_LABELS[route] ?? route
}

/** 旧快照里可能没有 `created_at`，缺字段时按缺字段显示。 */
function timeCell(value: number | undefined): string {
  return value === undefined ? "—" : formatUnixTime(value)
}

function ModelRows({ byModel }: { byModel: Record<string, ModelUsage> }) {
  const rows = Object.entries(byModel)
    .map(([model, item]) => ({ model, ...item }))
    .sort((a, b) => b.cost_usd - a.cost_usd || b.requests - a.requests)

  if (rows.length === 0) {
    return (
      <StateEmpty
        title="还没有模型调用"
      />
    )
  }

  return (
    <Table className="text-[12.5px]">
      <TableHeader>
        <TableRow>
          <TableHead className="h-7">模型</TableHead>
          <TableHead className="h-7 text-right">次数</TableHead>
          <TableHead className="hidden h-7 text-right sm:table-cell">
            Token 入 / 出
          </TableHead>
          <TableHead className="h-7 text-right">成本</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody className="divide-y divide-border/60">
        {rows.map((row) => (
          <TableRow key={row.model}>
            <TableCell className="py-1.5">
              {/* 模型名可能很长（带 provider 前缀），截断但保留完整名的 tooltip。 */}
              <span
                title={row.model}
                className="block max-w-[15rem] truncate font-mono text-[11px]"
              >
                {row.model}
              </span>
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatInt(row.requests)}
            </TableCell>
            <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground sm:table-cell">
              {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {costText(
                row.cost_usd,
                row.prompt_tokens + row.completion_tokens,
                row.cost_source
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

function RecentRows({ recent }: { recent: RecentUsage[] }) {
  const rows = recent.slice(-RECENT_ROWS).reverse()

  if (rows.length === 0) {
    return (
      <StateEmpty
        title="还没有调用记录"
      />
    )
  }

  return (
    <Table className="text-[12.5px]">
      <TableHeader>
        <TableRow>
          <TableHead className="h-7">时间</TableHead>
          <TableHead className="h-7">接口</TableHead>
          <TableHead className="hidden h-7 sm:table-cell">模型</TableHead>
          <TableHead className="hidden h-7 text-right md:table-cell">
            Token 入 / 出
          </TableHead>
          <TableHead className="h-7 text-right">延迟</TableHead>
          <TableHead className="h-7 text-right">成本</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody className="divide-y divide-border/60">
        {rows.map((row, index) => (
        // request_id 不唯一（重试会给同一 id 记两行），key 必须带位置。
          <TableRow key={`${row.request_id}-${index}`}>
            <TableCell className="py-1.5 font-mono text-[11px] tabular-nums text-muted-foreground">
              {timeCell(row.created_at)}
            </TableCell>
            <TableCell className="py-1.5">{routeLabel(row.route)}</TableCell>
            <TableCell className="hidden py-1.5 sm:table-cell">
              <span
                title={row.model}
                className="block max-w-[11rem] truncate font-mono text-[11px]"
              >
                {row.model}
              </span>
            </TableCell>
            <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground md:table-cell">
              {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatMs(row.latency_ms)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {costText(row.cost_usd, row.total_tokens, row.cost_source)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

/** `87.5` + `usd` → `$87.50`，不换算汇率。 */
function money(amount: number, unit: string): string {
  return `${unit === "cny" ? "¥" : "$"}${amount.toFixed(2)}`
}

/**
 * 余额块：读本地快照、不打外部接口；「近 N 小时」用窗口首尾差，单次采样在并发下会互相污染，只标 `≈`。
 */
export function UsageBalance({
  balance,
}: {
  balance: BalanceOverview | null
}) {
  if (balance === null) {
    return null
  }

  const rows = balance.providers
  if (rows.length === 0) {
    return (
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">余额</h3>
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          未配置
        </p>
      </section>
    )
  }

  return (
    <section className="min-w-0">
      <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">余额</h3>
      <Table className="text-[12.5px]">
        <TableHeader>
          <TableRow>
            <TableHead className="h-7">渠道</TableHead>
            <TableHead className="h-7 text-right">余额</TableHead>
            <TableHead className="h-7 text-right">
              近 {formatInt(balance.window_hours)} 小时
            </TableHead>
            <TableHead className="hidden h-7 text-right sm:table-cell">
              采样
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody className="divide-y divide-border/60">
          {rows.map((row) => (
            <TableRow key={row.provider_id}>
              <TableCell className="py-1.5">
                <span className="block max-w-[15rem] truncate text-[12px]">
                  {row.label}
                </span>
                <span className="font-mono text-[11px] text-muted-foreground">
                  {row.provider_id}
                </span>
              </TableCell>
              <TableCell className="py-1.5 text-right tabular-nums">
                {row.latest_amount === null
                  ? "未采集"
                  : money(row.latest_amount, row.unit)}
              </TableCell>
              <TableCell className="py-1.5 text-right tabular-nums">
                {row.window.spent === null
                  ? "—"
                  : row.window.recharged
                    ? "窗口内充值过"
                    : money(row.window.spent, row.unit)}
              </TableCell>
              <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground sm:table-cell">
                {formatInt(row.window.samples)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  )
}

/** 两张表上下排，各自带标题与空态。 */
export function UsageTables({ usage }: { usage: UsageSnapshot }) {
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">
          按模型
        </h3>
        <ModelRows byModel={usage.by_model} />
      </section>
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">
          最近调用
        </h3>
        <RecentRows recent={usage.recent} />
      </section>
    </div>
  )
}
