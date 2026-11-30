/**
 * 仪表盘的数据接线。
 *
 * 为什么不复用设置里的 `useUsageData()`：那个 hook 会 `reportHealth()`、出错时
 * 还要 `openSettings("token")` —— 都是聊天页 `AppStateProvider` 的能力。
 * 控制台是独立入口，没有那个 Provider，直接复用会在运行时抛错。
 * 所以这里只抄「并行取、分类处理、可取消」这套骨架，数据形状保持一致，
 * 好让 `UsageKpiStrip` / `UsageCharts` / `UsageBalance` 这些纯展示组件直接复用。
 *
 * ## 必选与旁路
 *
 * 必选：`/admin/usage`、`/admin/resilience` —— 拉不到就是这一页坏了。
 * 旁路：`/admin/balance`、`/admin/audit/stats`、`/metrics` —— 拉不到降级成 null，
 * 在对应小节的标题旁边写「暂不可用」，而不是把整页打成错误态。
 * 理由同设置里的余额：旁路信息失败不该让人连 KPI 都看不了。
 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  fetchAuditStats,
  fetchBalanceOverview,
  fetchMetrics,
  fetchResilience,
  fetchUsage,
  type AuditStats,
  type BalanceOverview,
  type ResilienceSnapshot,
  type UsageSnapshot,
} from "@/lib/api"
import { parseHttpMetrics, type HttpMetrics } from "@/lib/prometheus"

/**
 * `recent` 要多少条。
 *
 * 与设置里的用量面板取同一个值：200 条是「够画走势又不至于让响应变大」的折中。
 * 少了曲线只有 20 个点看不出趋势，多了每次刷新都在传一份越来越长的明细。
 */
const RECENT_LIMIT = 200

export type DashboardData = {
  usage: UsageSnapshot
  resilience: ResilienceSnapshot
  /** `null` = 这次没拉到（旁路）。 */
  balance: BalanceOverview | null
  /** `null` = 这次没拉到（旁路）。 */
  audit: AuditStats | null
  /** `null` = 这次没拉到（旁路）。 */
  http: HttpMetrics | null
}

export type DashboardState =
  | { phase: "loading" }
  | { phase: "ready"; data: DashboardData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

export function useDashboardData() {
  // 初值即 loading：effect 里不必再 setState 一次（同 `useUsageData` 的理由）。
  const [state, setState] = useState<DashboardState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchUsage(controller.signal, RECENT_LIMIT),
      fetchResilience(controller.signal),
      fetchBalanceOverview(controller.signal).catch(() => null),
      fetchAuditStats(controller.signal).catch(() => null),
      fetchMetrics(controller.signal)
        .then((text) => parseHttpMetrics(text))
        .catch(() => null),
    ])
      .then(([usage, resilience, balance, audit, http]) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ready",
          data: { usage, resilience, balance, audit, http },
          fetchedAt: Date.now(),
        })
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

  const refresh = useCallback(() => {
    // 在事件回调里切态：点一下立刻回骨架屏，而不是等新数据回来才知道点到了。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
