/**
 * 仪表盘数据接线：`/admin/usage`、`/admin/resilience` 必选，balance/audit/metrics 旁路降级 null；
 * 不复用 `useUsageData()`，它依赖控制台没有的 `AppStateProvider`。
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

/** 与设置里的用量面板同值：够画走势，又不至于让响应变大。 */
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
  // 初值即 loading，effect 里不必再 setState。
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
    // 点一下立刻回骨架屏，不等新数据回来。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
