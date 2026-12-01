/** 「使用量与账单」的数据获取：三个端点并发拉；侧栏连通性只由 `network_error` 改变，abort 与 401 都不算断连。 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  fetchBalanceOverview,
  fetchResilience,
  fetchUsage,
  type BalanceOverview,
  type ResilienceSnapshot,
  type UsageSnapshot,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { formatUsd } from "@/lib/format"

export type UsageData = {
  usage: UsageSnapshot
  /** 熔断器 / 并发 / 超时，来自 `/admin/resilience`。 */
  resilience: ResilienceSnapshot
/** 余额旁路：`null` = 这次没拉到，只隐藏余额块，不影响整块面板。 */
  balance: BalanceOverview | null
}

export type UsageState =
  | { phase: "loading" }
  | { phase: "ready"; data: UsageData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

/** 画曲线要 200 条（后端默认 20 条，点太少看不出走势）。 */
const RECENT_LIMIT = 200

export function useUsageData() {
  const [state, setState] = useState<UsageState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  const { reportHealth } = useAppState()

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchUsage(controller.signal, RECENT_LIMIT),
      fetchResilience(controller.signal),
      fetchBalanceOverview(controller.signal).catch(() => null),
    ])
      .then(([usage, resilience, balance]) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ready",
          data: { usage, resilience, balance },
          fetchedAt: Date.now(),
        })
        reportHealth({ ok: true })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        const apiError =
          error instanceof ApiError
            ? error
            : new ApiError("network_error", "无法连接到后端服务")
        setState({ phase: "error", error: apiError })
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce, reportHealth])

  const refresh = useCallback(() => {
    // 在事件回调里切态：effect 里同步 setState 会被 react 规则拦截。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}

/** 成本文案：0 不等于免费，没有价格可查时显示「未收录」。 */
export function costText(
  costUsd: number,
  _tokens: number,
  costSource?: "price_table" | "none"
): string {
  // 旧快照没有 costSource，退回按金额判断。
  if (costSource === "none") {
    return "未收录"
  }
  return formatUsd(costUsd)
}
