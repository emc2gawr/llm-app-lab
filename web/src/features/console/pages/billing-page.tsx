/**
 * 账单页（只读）。
 *
 * ## 数据从哪来
 *
 * `/admin/usage` 的 `by_model`（进程内累计）+ `/admin/balance` 的最新样本。
 * 长期历史不在这里：日志页读落盘明细（D1），这一页只回答「这一程花了多少、
 * 花在哪几个模型上」。页头写明边界，否则有人会拿它对上游账单。
 *
 * ## 为什么成本要分「价格表 / 未收录」
 *
 * `cost_usd` 为 0 有两种完全不同的含义：这个模型不要钱，或者价格表里没这个模型
 * 所以算不出来。后端用 `cost_source` 明确区分（`price_table` / `none`），
 * 界面必须把它显示出来 —— 一个 `$0.00` 在这两种情况下都出现，等于撒谎。
 *
 * ## 余额
 *
 * 余额读不到时**不显示 0**：空样本写「还没有余额样本」，绝不落成 `$0.00`。
 */

import { useEffect, useState } from "react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  PageHeader,
  Panel,
  StatCard,
  StatCardRow,
  TD_CLASS,
  TH_CLASS,
} from "@/features/console/console-ui"
import { costText } from "@/features/usage/use-usage-data"
import { UsageBalance } from "@/features/usage/usage-tables"
import {
  ApiError,
  fetchBalanceOverview,
  fetchUsage,
  type BalanceOverview,
  type UsageSnapshot,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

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
          setState({ phase: "ready", data: { usage, balance }, fetchedAt: Date.now() })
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
  const models =
    usage === null
      ? []
      : Object.entries(usage.by_model).sort(
          (left, right) => right[1].cost_usd - left[1].cost_usd
        )

  const unpriced = models.filter(
    ([, row]) => (row.cost_source ?? (row.cost_usd > 0 ? "price_table" : "none")) === "none"
  ).length

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="账单"
        description="各模型的成本与渠道余额。重启服务后清零，明细在「日志」。"
        actions={
          <>
            {fetchedAt === null ? null : (
              <span className="text-[11px] text-muted-foreground">
                更新于 {formatUnixTime(Math.floor(fetchedAt / 1000))}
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

      {state.phase === "loading" ? (
        <StateLoading rows={5} />
      ) : state.phase === "error" ? (
        <StateError error={state.error} onRetry={refresh} />
      ) : usage === null ? null : (
        <>
          <StatCardRow>
            <StatCard
              label="累计成本"
              value={costText(usage.cost_usd, usage.total_tokens)}
              hint="按价格表估算"
            />
            <StatCard
              label="调用次数"
              value={formatInt(usage.requests)}
              hint="本次运行以来"
            />
            <StatCard
              label="Token 总量"
              value={formatInt(usage.total_tokens)}
              hint={`入 ${formatInt(usage.prompt_tokens)} / 出 ${formatInt(
                usage.completion_tokens
              )}`}
            />
            <StatCard
              label="未收录价格"
              value={formatInt(unpriced)}
              hint={`有 ${formatInt(models.length)} 个模型产生了费用`}
              danger={unpriced > 0}
            />
          </StatCardRow>

          <Panel title="按模型" description="成本从高到低" flush>
            {models.length === 0 ? (
              <p className="px-4 py-8 text-[11px] leading-relaxed text-muted-foreground">
                还没有产生费用。发一条消息后这里会按模型显示。
              </p>
            ) : (
              <div className="min-w-0 overflow-x-auto">
                <table className="w-full min-w-[42rem] border-collapse">
                  <thead className="bg-foreground/[0.03]">
                    <tr>
                      <th className={TH_CLASS}>模型</th>
                      <th className={cn(TH_CLASS, "text-right")}>调用</th>
                      <th className={cn(TH_CLASS, "text-right")}>Token 入 / 出</th>
                      <th className={cn(TH_CLASS, "text-right")}>成本</th>
                      <th className={TH_CLASS}>价格来源</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {models.map(([model, row]) => (
                      <tr key={model} className="hover:bg-foreground/[0.02]">
                        <td className={cn(TD_CLASS, "font-mono text-[12px]")}>
                          <span title={model} className="block max-w-[26rem] truncate">
                            {model}
                          </span>
                        </td>
                        <td className={cn(TD_CLASS, "text-right tabular-nums text-muted-foreground")}>
                          {formatInt(row.requests)}
                        </td>
                        <td className={cn(TD_CLASS, "text-right tabular-nums text-muted-foreground")}>
                          {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
                        </td>
                        <td className={cn(TD_CLASS, "text-right tabular-nums")}>
                          {costText(
                            row.cost_usd,
                            row.prompt_tokens + row.completion_tokens,
                            row.cost_source
                          )}
                        </td>
                        <td className={cn(TD_CLASS, "text-[11px] text-muted-foreground")}>
                          {row.cost_source === "none" ? "未收录" : "价格表"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          {/* 余额块不写标题：`UsageBalance` 自带一个「余额」小标题。 */}
          <Panel description="各渠道余额；读不到时显示「未知」，不会当成 0">
            {balance === null ? (
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                余额读不到时显示「未知」，不会当成 0。
              </p>
            ) : (
              <UsageBalance balance={balance} />
            )}
          </Panel>

          <p className="text-[11px] leading-relaxed text-muted-foreground">
            成本按价格表估算；显示「未收录」的模型是价格表里没有，不是不收费。
          </p>
        </>
      )}
    </div>
  )
}
