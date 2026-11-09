/**
 * 运行状态页的数据获取。
 *
 * 三个端点并发拉（旧页面 `page.py:735-737` 也是 `Promise.all`）：
 * 串行会让总耗时变成三者之和，而这三者互不依赖，
 * 且任一个慢都会拖住整页刷新。
 *
 * 抽成 hook 而不是写在页面里：页面已经有 4 个区域要渲染，
 * 再混进 fetch/abort/状态机就很难扫读。
 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  fetchMetrics,
  fetchResilience,
  fetchUsage,
  type ResilienceSnapshot,
  type UsageSnapshot,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

export type OpsData = {
  usage: UsageSnapshot
  resilience: ResilienceSnapshot
  /** Prometheus 文本，不解析。 */
  metrics: string
}

export type OpsState =
  | { phase: "loading" }
  | { phase: "ready"; data: OpsData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

export function useOpsData() {
  // 初值即 loading，effect 里不必再 setState 一次（同 AppStateProvider 的理由）。
  const [state, setState] = useState<OpsState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  // 本页是唯一会持续打后端的地方，所以它也顺手当"连通性探针"：
  // 三个端点全挂时把侧栏的「后端 已连接」纠正成未连接，
  // 否则会出现"这一页说连不上、侧栏说连着"的自相矛盾。
  // 用 reportHealth 直接写状态而不是 refreshHealth 重新探测——
  // 后者会 bump nonce，与这里的失败回调形成无限重试循环。
  const { reportHealth } = useAppState()

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchUsage(controller.signal),
      fetchResilience(controller.signal),
      fetchMetrics(controller.signal),
    ])
      .then(([usage, resilience, metrics]) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ready",
          data: { usage, resilience, metrics },
          fetchedAt: Date.now(),
        })
        reportHealth({ ok: true })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        // 主动取消（切走页面 / 再次刷新）不算失败。
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        const apiError =
          error instanceof ApiError
            ? error
            : new ApiError("network_error", "无法连接到后端服务")
        setState({ phase: "error", error: apiError })
        // 只有"连不上"才改口侧栏。401 说明后端是活的（只是缺 token），
        // 把它当成断连会让侧栏跟着错。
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
    // 在事件回调里切态（不在 effect 里），点击后立刻能看到"刷新中"。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
