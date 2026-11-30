/**
 * 日志页：调用历史（落盘，D1）。
 *
 * 版式照 new-api 的「使用日志」页真机抄（`http://127.0.0.1:3100/usage-logs`）：
 * 页头 + 筛选条（统计药丸 + 重置/搜索）+ 表格卡片 + 底栏分页。
 *
 * 和 P1 那版的区别不只是好看：那版读的是**进程内**账本，最多 1000 条、重启归零，
 * 所以「只能看到五次调用」不是分页没写，而是历史根本没留下来。现在读
 * `/admin/usage` 的 `events`（SQLite，30 天保留），游标翻页，能一直翻到最早一条。
 *
 * 分页为什么是游标不是页码：历史表只增不减，页码要 `COUNT(*)` + `OFFSET`，
 * 越翻越慢；`before_id` 在自增主键上是索引直查。代价是只能往前翻，所以
 * 「上一页」用游标栈实现（翻回来的时候把用过的游标弹出来即可）。
 */

import { useCallback, useEffect, useState } from "react"
import { ScrollTextIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { StateError, StateLoading } from "@/components/state"
import {
  EmptyState,
  FilterBar,
  PageHeader,
  Pager,
  Panel,
  TD_CLASS,
  TH_CLASS,
  TableShell,
} from "@/features/console/console-ui"
import { StatPill, StatPillRow } from "@/features/console/console-blocks"
import { ApiError, fetchUsageHistory, type UsageEvent } from "@/lib/api"
import { cn } from "@/lib/utils"

/** 路由 → 人话。未知路由原样显示，不假装认识。 */
const ROUTE_LABELS: Record<string, string> = {
  "/v1/chat/completions": "对话",
  "/v1/ask": "问答",
  "/v1/search": "检索",
  "/v1/extract": "抽取",
  "/v1/agent/chat": "Agent",
}

/** 时间范围预设。`since` 传秒级时间戳，后端按 `created_at` 范围过滤。 */
const RANGES: Array<{ id: string; label: string; hours: number | null }> = [
  { id: "all", label: "全部时间", hours: null },
  { id: "1h", label: "最近 1 小时", hours: 1 },
  { id: "24h", label: "最近 24 小时", hours: 24 },
  { id: "7d", label: "最近 7 天", hours: 24 * 7 },
]

type Filters = {
  route: string
  model: string
  provider: string
  range: string
}

const EMPTY_FILTERS: Filters = { route: "", model: "", provider: "", range: "all" }

type Page = {
  events: UsageEvent[]
  total: number
  hasMore: boolean
  nextBeforeId: number | null
}

/** 调用时间要带日期：跨天以后只看时分秒会分不清是哪天。 */
function formatTimestamp(seconds: number): string {
  if (!Number.isFinite(seconds)) {
    return "—"
  }
  const date = new Date(seconds * 1000)
  const pad = (value: number) => String(value).padStart(2, "0")
  return `${String(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

export function LogsPage() {
  // 草稿（输入框里的值）与已应用的筛选分开：改输入不该立刻发请求。
  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS)
  const [applied, setApplied] = useState<Filters>(EMPTY_FILTERS)
  const [pageSize, setPageSize] = useState(50)

  const [page, setPage] = useState<Page | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  // 游标栈：翻回上一页时把上次的 before_id 弹出来。
  const [cursors, setCursors] = useState<Array<number | undefined>>([undefined])
  const [cursorIndex, setCursorIndex] = useState(0)

  const load = useCallback(
    async (cursor: number | undefined, signal: AbortSignal): Promise<Page> => {
      const preset = RANGES.find((item) => item.id === applied.range)
      const since =
        preset === undefined || preset.hours === null
          ? undefined
          : Math.floor(Date.now() / 1000) - preset.hours * 3600
      const result = await fetchUsageHistory(
        {
          route: applied.route === "" ? undefined : applied.route,
          model: applied.model.trim() === "" ? undefined : applied.model.trim(),
          provider: applied.provider.trim() === "" ? undefined : applied.provider.trim(),
          since,
          limit: pageSize,
          before_id: cursor,
        },
        signal
      )
      return {
        events: result.events ?? [],
        total: result.history_total ?? 0,
        hasMore: result.has_more ?? false,
        nextBeforeId: result.next_before_id ?? null,
      }
    },
    [applied, pageSize]
  )

  useEffect(() => {
    const controller = new AbortController()
    void load(cursors[cursorIndex], controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setPage(result)
          setError(null)
          setLoading(false)
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            cause instanceof ApiError
              ? cause
              : new ApiError("network_error", "无法连接到后端服务", { detail: cause })
          )
          setLoading(false)
        }
      })
    return () => {
      controller.abort()
    }
  }, [cursors, cursorIndex, load])

  function reload() {
    setLoading(true)
    setCursors((current) => current.slice())
  }

  function search() {
    setLoading(true)
    setApplied(draft)
    setCursors([undefined])
    setCursorIndex(0)
  }

  function reset() {
    setDraft(EMPTY_FILTERS)
    setLoading(true)
    setApplied(EMPTY_FILTERS)
    setCursors([undefined])
    setCursorIndex(0)
  }

  const events = page?.events ?? []
  const pagedTokens = events.reduce((sum, item) => sum + item.total_tokens, 0)
  const pagedCost = events.reduce((sum, item) => sum + item.cost_usd, 0)
  const priced = events.some((item) => item.cost_source === "price_table")

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="日志"
        description="每一次成功调用一行，落盘保留 30 天；进程重启不影响历史。"
        actions={
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 px-2.5 text-[11px]"
            onClick={reload}
            disabled={loading}
          >
            刷新
          </Button>
        }
      />

      <FilterBar>
        <div className="grid grid-cols-[repeat(auto-fit,minmax(10rem,1fr))] gap-2">
          <select
            aria-label="时间范围"
            value={draft.range}
            onChange={(event) => {
              setDraft({ ...draft, range: event.target.value })
            }}
            className="h-7 rounded-md border border-border/60 bg-transparent px-2 text-[11px]"
          >
            {RANGES.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
          <select
            aria-label="路由"
            value={draft.route}
            onChange={(event) => {
              setDraft({ ...draft, route: event.target.value })
            }}
            className="h-7 rounded-md border border-border/60 bg-transparent px-2 text-[11px]"
          >
            <option value="">全部路由</option>
            {Object.entries(ROUTE_LABELS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <Input
            aria-label="按模型筛选"
            placeholder="按模型筛选…"
            value={draft.model}
            onChange={(event) => {
              setDraft({ ...draft, model: event.target.value })
            }}
            className="h-7 text-[11px]"
          />
          <Input
            aria-label="按渠道筛选"
            placeholder="按渠道 id 筛选…"
            value={draft.provider}
            onChange={(event) => {
              setDraft({ ...draft, provider: event.target.value })
            }}
            className="h-7 text-[11px]"
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <StatPillRow>
            <StatPill label="本页记录" value={String(events.length)} />
            <StatPill label="本页 token" value={pagedTokens.toLocaleString()} />
            <StatPill
              label="本页成本"
              value={priced ? `$${pagedCost.toFixed(6)}` : "未收录价格"}
            />
          </StatPillRow>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-[11px]"
              onClick={reset}
            >
              重置
            </Button>
            <Button
              type="button"
              size="sm"
              className="h-7 bg-foreground px-2.5 text-[11px] text-background hover:bg-foreground/90"
              onClick={search}
            >
              搜索
            </Button>
          </div>
        </div>
      </FilterBar>

      {loading ? (
        <StateLoading rows={6} rowClassName="h-9" />
      ) : error !== null ? (
        <StateError error={error} onRetry={reload} />
      ) : (
        <TableShell
          head={
            <tr>
              <th className={TH_CLASS}>时间</th>
              <th className={TH_CLASS}>路由</th>
              <th className={TH_CLASS}>模型</th>
              <th className={TH_CLASS}>渠道</th>
              <th className={cn(TH_CLASS, "text-right")}>Token 入 / 出</th>
              <th className={cn(TH_CLASS, "text-right")}>缓存</th>
              <th className={cn(TH_CLASS, "text-right")}>延迟</th>
              <th className={cn(TH_CLASS, "text-right")}>成本</th>
            </tr>
          }
          empty={
            events.length === 0 ? (
              <EmptyState
                icon={<ScrollTextIcon className="size-4" />}
                title="没有符合条件的调用"
                description="换一个时间范围或筛选条件试试；如果这是刚起的新环境，先去聊天页发一条消息，这里就会有记录。"
              />
            ) : undefined
          }
          footer={
            page === null ? undefined : (
              <Pager
                total={page.total}
                pageSize={pageSize}
                onPageSizeChange={(size) => {
                  setLoading(true)
                  setPageSize(size)
                  setCursors([undefined])
                  setCursorIndex(0)
                }}
                hasPrev={cursorIndex > 0}
                hasNext={page.hasMore}
                onPrev={() => {
                  setLoading(true)
                  setCursorIndex((current) => Math.max(0, current - 1))
                }}
                onNext={() => {
                  if (page.nextBeforeId === null) {
                    return
                  }
                  setLoading(true)
                  const next = page.nextBeforeId
                  setCursors((current) => [...current.slice(0, cursorIndex + 1), next])
                  setCursorIndex(cursorIndex + 1)
                }}
                onFirst={() => {
                  setLoading(true)
                  setCursors([undefined])
                  setCursorIndex(0)
                }}
              />
            )
          }
        >
          {events.map((event) => (
            <tr key={event.id} className="hover:bg-foreground/[0.02]">
              <td
                className={cn(
                  TD_CLASS,
                  "whitespace-nowrap font-mono text-[12px] tabular-nums text-muted-foreground"
                )}
              >
                {formatTimestamp(event.created_at)}
              </td>
              <td className={TD_CLASS}>{ROUTE_LABELS[event.route] ?? event.route}</td>
              <td className={cn(TD_CLASS, "max-w-[18rem] truncate")} title={event.model}>
                {event.model}
              </td>
              <td className={cn(TD_CLASS, "font-mono text-[12px] text-muted-foreground")}>
                {event.provider}
              </td>
              <td className={cn(TD_CLASS, "text-right font-mono tabular-nums")}>
                {event.prompt_tokens} / {event.completion_tokens}
              </td>
              <td
                className={cn(
                  TD_CLASS,
                  "text-right font-mono tabular-nums text-muted-foreground"
                )}
              >
                {event.cached_tokens}
              </td>
              <td className={cn(TD_CLASS, "text-right font-mono tabular-nums")}>
                {event.latency_ms} ms
              </td>
              <td className={cn(TD_CLASS, "text-right font-mono tabular-nums")}>
                {event.cost_source === "price_table"
                  ? `$${event.cost_usd.toFixed(6)}`
                  : "未收录"}
              </td>
            </tr>
          ))}
        </TableShell>
      )}

      <Panel title="这些数字从哪来">
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          表格读的是后端落盘的历史（<span className="font-mono">data/usage.sqlite3</span>
          ，保留 30 天，每次成功调用一行）；仪表盘与账单页的「进程内」累计则是内存账本，
          进程重启归零 —— 两套数字口径不同，所以分开显示。成本按价格表计算，价格表里没有
          的模型显示「未收录」而不是 <span className="font-mono">$0.000000</span>
          （决策 B1：价格只读）。
        </p>
      </Panel>
    </div>
  )
}
