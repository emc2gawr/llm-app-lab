/**
 * 审计页（只读）。
 *
 * ## 这一页存在的理由
 *
 * `POST /admin/audit` 这个接口**故意不存在**：审计只能由业务动作产生，
 * 能由 HTTP 直接写入的「审计日志」等于一份谁都能伪造的日志，
 * 而它存在的全部意义就是「记录是真的」。所以这一页没有写操作，也永远不该有。
 *
 * ## 版式
 *
 * 照 new-api 的日志页：页头 + KPI 卡 + 筛选条卡片 + 表格卡片（表格自己带分页）。
 * 动作与结局都是后端给的闭集（`AuditStats.actions` / `outcomes`），各 6 个和 3 个，
 * 全部铺成一排 chip 比两次点击的下拉更快；闭集从接口拿而不是在 TS 里硬编码 ——
 * 后端加了动作而这里忘了同步，那个动作就永远筛不出来。
 *
 * ## 分页
 *
 * 游标是 `before_id`（本页最后一条的 id），不是页码：审计表只增不减，
 * 翻页期间新进来的记录不该把第二页推向「第一页的尾巴」。这里按「追加」而不是
 * 「翻页」处理：点一次「加载更早的记录」就在下面接 50 条，滚回去还能看见刚才那些。
 */

import { useCallback, useEffect, useState, type FormEvent } from "react"
import { SearchIcon, ShieldCheckIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  EmptyState,
  FilterBar,
  PageHeader,
  Panel,
  StatCard,
  StatCardRow,
  TD_CLASS,
  TH_CLASS,
} from "@/features/console/console-ui"
import {
  ApiError,
  fetchAudit,
  fetchAuditStats,
  type AuditEvent,
  type AuditStats,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

/** 每次取多少条。后端上限 500，50 是一屏能扫完的量。 */
const PAGE_SIZE = 50

/** 动作 → 中文。与 `src/lab/audit.py` 的 `ACTIONS` 对应；未知值原样显示。 */
const ACTION_LABELS: Record<string, string> = {
  "tool.call": "工具调用",
  "approval.request": "审批请求",
  "approval.decide": "审批决定",
  "config.change": "配置变更",
  "document.change": "知识库变更",
  "sandbox.run": "沙箱执行",
}

/**
 * 结局的色点。
 *
 * `denied`（被规则或用户拒掉）与 `failed`（试了但出错）必须分色：
 * 前者是规则生效、后者是系统有问题，运维看这两个词的反应完全不同。
 */
const OUTCOME_DOTS: Record<string, string> = {
  ok: "bg-emerald-500",
  denied: "bg-amber-500",
  failed: "bg-red-500",
}

const OUTCOME_LABELS: Record<string, string> = {
  ok: "成功",
  denied: "被拒",
  failed: "失败",
}

/** `at` 是 UTC ISO 串（`2026-11-30T15:04:05Z`），统一按本地时区显示。 */
function timeCell(raw: string): string {
  const parsed = Date.parse(raw)
  if (Number.isNaN(parsed)) {
    return raw
  }
  const date = new Date(parsed)
  const pad = (value: number) => String(value).padStart(2, "0")
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${formatUnixTime(
    Math.floor(parsed / 1000)
  )}`
}

type Filters = {
  action?: string
  outcome?: string
  target?: string
}

type AuditState = {
  phase: "loading" | "ready" | "error"
  error: ApiError | null
  events: AuditEvent[]
  hasMore: boolean
  nextBeforeId: number | null
  stats: AuditStats | null
  fetchedAt: number | null
  loadingMore: boolean
}

const INITIAL: AuditState = {
  phase: "loading",
  error: null,
  events: [],
  hasMore: false,
  nextBeforeId: null,
  stats: null,
  fetchedAt: null,
  loadingMore: false,
}

function toApiError(error: unknown): ApiError {
  return error instanceof ApiError
    ? error
    : new ApiError("network_error", "无法连接到后端服务")
}

export function AuditPage() {
  const [filters, setFilters] = useState<Filters>({})
  const [targetDraft, setTargetDraft] = useState("")
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<AuditState>(INITIAL)

  const { action, outcome, target } = filters

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchAudit({ action, outcome, target, limit: PAGE_SIZE }, controller.signal),
      // 统计只用来画 KPI 卡与筛选 chip：拉不到就不显示，不让整页报错。
      fetchAuditStats(controller.signal).catch(() => null),
    ])
      .then(([page, stats]) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ready",
          error: null,
          events: page.events,
          hasMore: page.has_more,
          nextBeforeId: page.next_before_id,
          stats,
          fetchedAt: Date.now(),
          loadingMore: false,
        })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setState((current) => ({ ...current, phase: "error", error: toApiError(error) }))
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [action, outcome, target, nonce])

  const loadMore = useCallback(async () => {
    if (state.nextBeforeId === null || state.loadingMore) {
      return
    }
    setState((current) => ({ ...current, loadingMore: true }))
    try {
      const page = await fetchAudit({
        action,
        outcome,
        target,
        limit: PAGE_SIZE,
        before_id: state.nextBeforeId ?? undefined,
      })
      setState((current) => ({
        ...current,
        events: [...current.events, ...page.events],
        hasMore: page.has_more,
        nextBeforeId: page.next_before_id,
        loadingMore: false,
      }))
    } catch (error: unknown) {
      setState((current) => ({
        ...current,
        loadingMore: false,
        error: toApiError(error),
      }))
    }
  }, [action, outcome, target, state.loadingMore, state.nextBeforeId])

  /**
   * 进入「加载中」只在**事件**里做（刷新、改筛选），不在 effect 里同步 setState：
   * 后者会让 React 多跑一轮渲染，且 lint 规则（set-state-in-effect）会告警。
   */
  const markLoading = useCallback(() => {
    setState((current) => ({ ...current, phase: "loading", error: null }))
  }, [])

  const refresh = useCallback(() => {
    markLoading()
    setNonce((current) => current + 1)
  }, [markLoading])

  const applyFilter = useCallback(
    (next: Partial<Filters>) => {
      markLoading()
      setFilters((current) => ({ ...current, ...next }))
    },
    [markLoading]
  )

  function submitTarget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const trimmed = targetDraft.trim()
    applyFilter({ target: trimmed === "" ? undefined : trimmed })
  }

  const stats = state.stats
  const counts = stats?.counts ?? {}
  const total = Object.values(counts).reduce((sum, count) => sum + count, 0)

  // `counts` 是按**动作**分组的（后端 `GROUP BY action`），不是按结局。
  // 结局分布只能从已加载的记录里数 —— 所以这几张卡必须标「加载的这批」。
  const pageOutcomes = state.events.reduce<Record<string, number>>((accumulator, event) => {
    accumulator[event.outcome] = (accumulator[event.outcome] ?? 0) + 1
    return accumulator
  }, {})

  const hasFilter = action !== undefined || outcome !== undefined || target !== undefined
  const busy = state.phase === "loading"

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="审计"
        description="工具调用、审批、配置与知识库变更、沙箱执行。审计表只增不减，没有任何接口能从 HTTP 直接写入一条记录。"
        actions={
          <>
            {state.fetchedAt === null ? null : (
              <span className="text-[11px] text-muted-foreground">
                更新于 {formatUnixTime(Math.floor(state.fetchedAt / 1000))}
              </span>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-[11px]"
              onClick={refresh}
              disabled={busy}
            >
              刷新
            </Button>
          </>
        }
      />

      <StatCardRow>
        <StatCard
          label="总记录"
          value={formatInt(total)}
          hint={stats === null ? "统计暂不可用" : `动作种类 ${formatInt(stats.actions.length)}`}
        />
        <StatCard
          label="已加载"
          value={formatInt(state.events.length)}
          hint={state.hasMore ? "还有更早的，可继续加载" : "已经到底"}
        />
        <StatCard
          label="其中成功"
          value={formatInt(pageOutcomes.ok ?? 0)}
          hint="本页口径，不是全表"
        />
        <StatCard
          label="被拒 / 失败"
          value={`${formatInt(pageOutcomes.denied ?? 0)} / ${formatInt(pageOutcomes.failed ?? 0)}`}
          hint="被拒=规则生效，失败=系统出错"
          danger={(pageOutcomes.failed ?? 0) > 0}
        />
      </StatCardRow>

      <FilterBar>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] text-muted-foreground">动作</span>
          <FilterChip
            active={action === undefined}
            label="全部"
            onClick={() => {
              applyFilter({ action: undefined })
            }}
          />
          {(stats?.actions ?? []).map((value) => (
            <FilterChip
              key={value}
              active={action === value}
              label={ACTION_LABELS[value] ?? value}
              onClick={() => {
                applyFilter({ action: action === value ? undefined : value })
              }}
            />
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] text-muted-foreground">结局</span>
          <FilterChip
            active={outcome === undefined}
            label="全部"
            onClick={() => {
              applyFilter({ outcome: undefined })
            }}
          />
          {(stats?.outcomes ?? []).map((value) => (
            <FilterChip
              key={value}
              active={outcome === value}
              label={OUTCOME_LABELS[value] ?? value}
              onClick={() => {
                applyFilter({ outcome: outcome === value ? undefined : value })
              }}
            />
          ))}

          <form onSubmit={submitTarget} className="ml-auto flex items-center gap-1">
            <input
              type="search"
              value={targetDraft}
              onChange={(event) => {
                setTargetDraft(event.target.value)
              }}
              placeholder="目标包含…"
              aria-label="按目标筛选"
              className="h-7 w-44 rounded-md border border-border/60 bg-transparent px-2.5 text-[11px] outline-none placeholder:text-muted-foreground/70 focus-visible:border-foreground/25"
            />
            <Button type="submit" variant="ghost" size="sm" className="h-7 px-2 text-[11px]">
              <SearchIcon className="size-3" aria-hidden="true" />
              筛选
            </Button>
            {hasFilter ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setTargetDraft("")
                  setFilters({})
                }}
                className="h-7 px-2 text-[11px] text-muted-foreground"
              >
                清空
              </Button>
            ) : null}
          </form>
        </div>
      </FilterBar>

      {state.phase === "loading" ? (
        <StateLoading rows={6} />
      ) : state.phase === "error" ? (
        state.error === null ? null : (
          <StateError error={state.error} onRetry={refresh} />
        )
      ) : (
        <Panel
          title="记录"
          description="最新在上；点底部按钮往前翻，已加载的不会丢"
          flush
        >
          {state.events.length === 0 ? (
            <div className="px-4 py-10">
              <EmptyState
                icon={<ShieldCheckIcon className="size-4" />}
                title={hasFilter ? "这个筛选条件下没有记录" : "还没有审计记录"}
                description={
                  hasFilter
                    ? "换个动作或结局试试，或者清空筛选。"
                    : "工具调用、配置变更这类动作发生后才会出现。"
                }
              />
            </div>
          ) : (
            <>
              <div className="min-w-0 overflow-x-auto">
                <table className="w-full min-w-[46rem] border-collapse">
                  <thead className="bg-foreground/[0.03]">
                    <tr>
                      <th className={TH_CLASS}>时间</th>
                      <th className={TH_CLASS}>动作</th>
                      <th className={TH_CLASS}>结局</th>
                      <th className={TH_CLASS}>目标</th>
                      <th className={TH_CLASS}>明细</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {state.events.map((event) => (
                      <tr
                        key={`${event.id ?? "x"}-${event.request_id}`}
                        className="hover:bg-foreground/[0.02]"
                      >
                        <td
                          className={cn(
                            TD_CLASS,
                            "whitespace-nowrap font-mono text-[11px] tabular-nums text-muted-foreground"
                          )}
                        >
                          {timeCell(event.at)}
                        </td>
                        <td className={cn(TD_CLASS, "whitespace-nowrap")}>
                          {ACTION_LABELS[event.action] ?? event.action}
                        </td>
                        <td className={cn(TD_CLASS, "whitespace-nowrap")}>
                          <span className="flex items-center gap-1.5">
                            <span
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                OUTCOME_DOTS[event.outcome] ?? "bg-foreground/30"
                              )}
                              aria-hidden="true"
                            />
                            {OUTCOME_LABELS[event.outcome] ?? event.outcome}
                          </span>
                        </td>
                        <td className={TD_CLASS}>
                          <span
                            title={event.target}
                            className="block max-w-[22rem] truncate font-mono text-[11px]"
                          >
                            {event.target === "" ? "—" : event.target}
                          </span>
                        </td>
                        <td className={TD_CLASS}>
                          <span
                            title={event.detail}
                            className="block max-w-[24rem] truncate text-[11px] text-muted-foreground"
                          >
                            {event.detail === "" ? "—" : event.detail}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex items-center justify-between gap-3 border-t border-border/60 bg-card/40 px-3 py-2">
                <p className="text-[11px] text-muted-foreground">
                  已加载 <span className="font-mono tabular-nums">{state.events.length}</span> 条
                </p>
                {state.hasMore ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={loadMore}
                    disabled={state.loadingMore}
                    className="h-7 px-2.5 text-[11px]"
                  >
                    {state.loadingMore ? "加载中…" : "加载更早的记录"}
                  </Button>
                ) : (
                  <p className="text-[11px] text-muted-foreground/60">没有更早的记录了</p>
                )}
              </div>
            </>
          )}
        </Panel>
      )}
    </div>
  )
}

/** 一枚筛选 chip。选中态用实心前景，未选中用淡底。 */
function FilterChip({
  active,
  label,
  onClick,
}: {
  active: boolean
  label: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "inline-flex h-6 items-center rounded-full px-2.5 text-[11px] leading-none transition-colors duration-200 motion-reduce:transition-none",
        active
          ? "bg-foreground text-background"
          : "bg-foreground/[0.06] text-muted-foreground hover:bg-foreground/[0.10] hover:text-foreground"
      )}
    >
      {label}
    </button>
  )
}
