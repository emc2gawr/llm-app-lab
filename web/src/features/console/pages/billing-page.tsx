/**
 * 账单页（P1，只读）。
 *
 * ## 数据从哪来
 *
 * `/admin/usage` 的 `by_model` + `/admin/balance` 的最新样本。**没有**新接口：
 * 决策 D1 把持久化账本排在 P3（`data/usage.sqlite3`），在那之前这一页读的是
 * 进程内账本，重启归零。所以页头与说明都要写清「不是账」，
 * 否则有人会拿它对上游账单，然后发现数字对不上。
 *
 * ## 为什么成本要分「价格表 / 未收录」
 *
 * `cost_usd` 为 0 有两种完全不同的含义：这个模型不要钱，或者价格表里没这个模型
 * 所以算不出来。后端用 `cost_source` 明确区分（`price_table` / `none`），
 * 界面必须把它显示出来 —— 一个 `$0.00` 在这两种情况下都出现，等于撒谎。
 *
 * ## 余额
 *
 * 余额读不到时**不显示 0**：`/admin/balance` 的样本可能为空（渠道没配余额查询、
 * 或上游接口失败）。空样本就写「还没有余额样本」，绝不落成 `$0.00`。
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
import { UsageBalance } from "@/features/usage/usage-tables"
import {
  ApiError,
  fetchBalanceOverview,
  fetchUsage,
  type BalanceOverview,
  type UsageSnapshot,
} from "@/lib/api"
import { formatInt } from "@/lib/format"

type BillingData = {
  usage: UsageSnapshot
  balance: BalanceOverview | null
}

type BillingState =
  | { phase: "loading" }
  | { phase: "ready"; data: BillingData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

/**
 * 两个端点并发：用量是主数据（必选），余额是旁路（失败就不显示那块）。
 * 串行会让首屏等到两者之和 —— 而余额那条要等上游账单接口，可能慢很多。
 */
function useBilling() {
  const [state, setState] = useState<BillingState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchUsage(controller.signal, 0),
      fetchBalanceOverview(controller.signal).catch(() => null),
    ])
      .then(([usage, balance]) => {
        if (!cancelled) {
          setState({
            phase: "ready",
            data: { usage, balance },
            fetchedAt: Date.now(),
          })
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

export function BillingPage() {
  const { state, refresh } = useBilling()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const usage = state.phase === "ready" ? state.data.usage : null
  const balance = state.phase === "ready" ? state.data.balance : null

  // 按成本从高到低：账单页第一眼要看的是「钱花在哪」。
  const models = useMemo(() => {
    if (usage === null) {
      return []
    }
    return Object.entries(usage.by_model).sort(
      (left, right) => right[1].cost_usd - left[1].cost_usd
    )
  }, [usage])

  const unpriced = models.filter(
    ([, row]) => (row.cost_source ?? (row.cost_usd > 0 ? "price_table" : "none")) === "none"
  ).length

  return (
    <ConsolePage title="账单" hint="只读 · 进程内账本">
      <div className="flex flex-col gap-6">
        <ConsoleToolbar
          description="按模型汇总的成本与各渠道余额。数字来自本进程的内存账本，重启归零；持久化账本在 P3（决策 D1）。"
          busy={busy}
          onRefresh={refresh}
          fetchedAt={fetchedAt}
        />

        {state.phase === "loading" ? (
          <StateLoading rows={5} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : usage === null ? null : (
          <>
            <StatPillRow>
              <StatPill
                label="累计成本"
                value={costText(usage.cost_usd, usage.total_tokens)}
              />
              <StatPill label="调用次数" value={formatInt(usage.requests)} />
              <StatPill label="token 总量" value={formatInt(usage.total_tokens)} />
              <StatPill label="模型数" value={formatInt(models.length)} />
              <StatPill label="未收录价格" value={formatInt(unpriced)} />
            </StatPillRow>

            <ConsoleSection title="按模型" hint="成本高到低" divided={false}>
              {models.length === 0 ? (
                <p className="text-xs leading-relaxed text-muted-foreground">
                  本进程还没有产生成本。发一条消息后这里会按模型分行。
                </p>
              ) : (
                <div className="min-w-0 overflow-x-auto overflow-hidden rounded-xl border border-border/60">
                  <Table className="text-[12.5px]">
                    <TableHeader>
                      <TableRow>
                        <TableHead className="h-7">模型</TableHead>
                        <TableHead className="h-7 text-right">调用</TableHead>
                        <TableHead className="hidden h-7 text-right md:table-cell">
                          token 入 / 出
                        </TableHead>
                        <TableHead className="h-7 text-right">成本</TableHead>
                        <TableHead className="hidden h-7 lg:table-cell">
                          价格来源
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody className="divide-y divide-border/60">
                      {models.map(([model, row]) => (
                        <TableRow key={model}>
                          <TableCell className="py-1.5">
                            <span
                              title={model}
                              className="block max-w-[26rem] truncate font-mono text-[11px]"
                            >
                              {model}
                            </span>
                          </TableCell>
                          <TableCell className="py-1.5 text-right tabular-nums text-muted-foreground">
                            {formatInt(row.requests)}
                          </TableCell>
                          <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground md:table-cell">
                            {formatInt(row.prompt_tokens)} /{" "}
                            {formatInt(row.completion_tokens)}
                          </TableCell>
                          <TableCell className="py-1.5 text-right tabular-nums">
                            {costText(
                              row.cost_usd,
                              row.prompt_tokens + row.completion_tokens,
                              row.cost_source
                            )}
                          </TableCell>
                          <TableCell className="hidden py-1.5 text-[11px] text-muted-foreground lg:table-cell">
                            {row.cost_source === "none" ? "未收录" : "价格表"}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </ConsoleSection>

            <div className="border-t border-border/60 pt-6">
              {balance === null ? (
                <>
                  <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">
                    余额
                  </h3>
                  <p className="text-xs leading-relaxed text-muted-foreground">
                    拉不到余额概览。余额是旁路信息：拉不到就显示「未知」，
                    不会落成 0 —— 0 是一个会让人误判「余额耗尽」的数字。
                  </p>
                </>
              ) : (
                <UsageBalance balance={balance} />
              )}
            </div>

            <p className="text-[11px] leading-relaxed text-muted-foreground">
              成本按 <span className="font-mono">src/lab/data/pricing.json</span>{" "}
              的单价在服务端算好；界面只读（决策 B1）。「未收录」的模型成本会落 0，
              那是算不出来，不是不要钱。
            </p>
          </>
        )}
      </div>
    </ConsolePage>
  )
}
