/**
 * 日志页（P1）：最近调用明细。
 *
 * ## 为什么是「最近」而不是「所有」
 *
 * 本期没有持久化调用日志：`/admin/usage` 的 `recent` 是进程内的环形缓冲
 * （最多 1000 条），进程重启就没了。所以这一页的正确定位是**排障看板**，
 * 不是账单对账 —— 后者要等 P3 把用量落进 `data/usage.sqlite3`（决策 D1）。
 * 页头那行「重启归零」是必要的边界说明，不是客套。
 *
 * ## 为什么只显示 200 条
 *
 * 与设置里的用量面板同一个取值：够看出最近的调用顺序与延迟分布，
 * 又不至于让一次响应变成几 MB。要更多得改后端环形缓冲容量，不在前端假装能翻页。
 *
 * ## 版式
 *
 * 「统计药丸 + 密集表」的组合借自 new-api 的 usage-logs 页
 * （`common-logs-stats.tsx` 的 StatBadge + `usage-logs-table.tsx` 的紧凑行），
 * 外框仍按本仓一层纸的规则，不叠卡片。
 */

import { useEffect, useMemo, useState } from "react"

import { StateError, StateLoading } from "@/components/state"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  ConsoleSection,
  ConsoleToolbar,
  StatPill,
  StatPillRow,
} from "@/features/console/console-blocks"
import { ConsolePage } from "@/features/console/console-page"
import { costText } from "@/features/usage/use-usage-data"
import {
  ApiError,
  fetchUsage,
  type RecentUsage,
  type UsageSnapshot,
} from "@/lib/api"
import { formatInt, formatMs, formatUnixTime } from "@/lib/format"

const RECENT_LIMIT = 200

/** 路由 → 中文。没见过的新路由原样显示，不静默吞掉。 */
const ROUTE_LABELS: Record<string, string> = {
  "/v1/chat/completions": "对话",
  "/v1/ask": "问答",
  "/v1/search": "检索",
  "/v1/extract": "抽取",
  "/v1/agent/chat": "Agent",
}

function routeLabel(route: string): string {
  return ROUTE_LABELS[route] ?? route
}

type LogsState =
  | { phase: "loading" }
  | { phase: "ready"; usage: UsageSnapshot; fetchedAt: number }
  | { phase: "error"; error: ApiError }

function useLogs() {
  const [state, setState] = useState<LogsState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchUsage(controller.signal, RECENT_LIMIT)
      .then((usage) => {
        if (!cancelled) {
          setState({ phase: "ready", usage, fetchedAt: Date.now() })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setState({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce])

  const refresh = () => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }

  return { state, refresh }
}

function RecentTable({ recent }: { recent: RecentUsage[] }) {
  // 后端按调用先后追加，最新在尾部；倒过来让最新一行在最上面。
  const rows = useMemo(() => [...recent].reverse(), [recent])

  if (rows.length === 0) {
    return (
      <p className="text-xs leading-relaxed text-muted-foreground">
        本进程还没有调用记录。发一条消息、或调用一次{" "}
        <span className="font-mono">/v1/chat/completions</span> 就会出现。
      </p>
    )
  }

  return (
    <div className="min-w-0 overflow-x-auto">
      <Table className="text-[12.5px]">
        <TableHeader>
          <TableRow>
            <TableHead className="h-7">时间</TableHead>
            <TableHead className="h-7">路由</TableHead>
            <TableHead className="h-7">模型</TableHead>
            <TableHead className="hidden h-7 lg:table-cell">渠道</TableHead>
            <TableHead className="h-7 text-right">token 入 / 出</TableHead>
            <TableHead className="hidden h-7 text-right md:table-cell">
              缓存
            </TableHead>
            <TableHead className="h-7 text-right">延迟</TableHead>
            <TableHead className="h-7 text-right">成本</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody className="divide-y divide-border/60">
          {rows.map((row, index) => (
            // request_id 不是唯一键：`/v1/extract` 重试会给同一个 id 记两行。
            <TableRow key={`${row.request_id}-${index}`}>
              <TableCell className="whitespace-nowrap py-1.5 font-mono text-[11px] tabular-nums text-muted-foreground">
                {formatUnixTime(row.created_at)}
              </TableCell>
              <TableCell className="whitespace-nowrap py-1.5">
                {routeLabel(row.route)}
              </TableCell>
              <TableCell className="py-1.5">
                <span
                  title={`${row.provider} / ${row.model}`}
                  className="block max-w-[12rem] truncate font-mono text-[11px]"
                >
                  {row.model}
                </span>
              </TableCell>
              <TableCell className="hidden py-1.5 lg:table-cell">
                <span className="block max-w-[9rem] truncate font-mono text-[11px] text-muted-foreground">
                  {row.provider}
                </span>
              </TableCell>
              <TableCell className="py-1.5 text-right tabular-nums text-muted-foreground">
                {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
              </TableCell>
              <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground md:table-cell">
                {row.cached_tokens > 0 ? formatInt(row.cached_tokens) : "—"}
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
    </div>
  )
}

export function LogsPage() {
  const { state, refresh } = useLogs()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const usage = state.phase === "ready" ? state.usage : null
  const recent = usage?.recent ?? []
  const avgLatencyMs =
    recent.length === 0
      ? null
      : recent.reduce((sum, row) => sum + row.latency_ms, 0) / recent.length

  return (
    <ConsolePage title="日志" hint="进程内 · 重启归零">
      <div className="flex flex-col gap-6">
        <ConsoleToolbar
          description="最近 200 次模型调用的明细。数据来自进程内账本，重启归零 —— 它是排障用的，不是账单；持久化的调用记录在 P3（决策 D1）。"
          busy={busy}
          onRefresh={refresh}
          fetchedAt={fetchedAt}
        />

        {state.phase === "loading" ? (
          <StateLoading rows={6} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : (
          <>
            <StatPillRow>
              <StatPill label="本进程调用" value={formatInt(usage?.requests ?? 0)} />
              <StatPill label="token 总量" value={formatInt(usage?.total_tokens ?? 0)} />
              <StatPill
                label="缓存命中 token"
                value={formatInt(usage?.cached_tokens ?? 0)}
              />
              <StatPill
                label="平均延迟"
                value={avgLatencyMs === null ? "—" : formatMs(avgLatencyMs)}
              />
              <StatPill
                label="成本合计"
                value={costText(usage?.cost_usd ?? 0, usage?.total_tokens ?? 0)}
              />
            </StatPillRow>

            <ConsoleSection
              title="最近调用"
              hint={`显示最近 ${formatInt(recent.length)} 条`}
            >
              <div className="min-w-0 overflow-hidden rounded-xl border border-border/60">
                <RecentTable recent={recent} />
              </div>
            </ConsoleSection>
          </>
        )}
      </div>
    </ConsolePage>
  )
}
