/**
 * 「使用量与账单」的数据获取。
 *
 * 两个端点并发拉（`Promise.all`）：串行会让总耗时变成两者之和，而
 * `/admin/usage` 与 `/admin/resilience` 互不依赖，任一慢都会拖住整块面板。
 *
 * 抽成 hook 而不是写在分区里：分区要渲染 KPI 带、两张图、两张表、一个
 * 折叠块，再混进 fetch/abort/状态机就很难扫读。
 *
 * ## 谁负责「后端还活着吗」
 *
 * 全站原来只有运行状态页（已删除的 `features/ops/`）在持续打后端，它顺手
 * 当连通性探针：失败时把侧栏的「后端 已连接」纠正成未连接。这个职责现在
 * 落到这里 —— 设置弹窗的「使用量与账单」是唯一会反复刷新后端的界面。
 *
 * 三条边界照抄原来的做法，不要改：
 *
 * 1. **主动取消不算失败**（`code === "aborted"`）：切走分区 / 连点刷新都会
 *    触发 abort，把它报成断连会让侧栏闪一下红。
 * 2. **只有 `network_error` 才改口侧栏**：401 说明后端是活的（只是缺 token），
 *    当成断连会让两处状态自相矛盾。
 * 3. 成功时 `reportHealth({ ok: true })`。
 */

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
  /**
   * 余额概览（`/admin/balance`，读本地快照）。
   *
   * `null` = 这次没拉到。它是旁路信息：拉不到就不显示余额块，而不是把整块
   * 用量面板打成错误态 —— 与「模型清单失败不影响发消息」同一条取舍。
   */
  balance: BalanceOverview | null
}

export type UsageState =
  | { phase: "loading" }
  | { phase: "ready"; data: UsageData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

/**
 * `recent` 要多少条。
 *
 * 后端默认只回 20 条，那时累积成本曲线只有 20 个点、看不出走势；
 * 200 条是够画曲线又不至于让一次响应变大的折中（渲染上两张图和一张表
 * 都只取尾部，见 `usage-charts.tsx` / `usage-tables.tsx`）。
 */
const RECENT_LIMIT = 200

export function useUsageData() {
  // 初值即 loading，effect 里不必再 setState 一次（同 AppStateProvider 的理由）。
  const [state, setState] = useState<UsageState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  const { reportHealth } = useAppState()

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchUsage(controller.signal, RECENT_LIMIT),
      fetchResilience(controller.signal),
      // 余额是旁路：失败降级成 `null`，不参与「后端是否健康」的判断。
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
    // 在事件回调里切态（不在 effect 里同步 setState，`react(set-state-in-effect)`
    // 会拦）；点一下就能看到骨架屏，而不是等到新数据回来才知道点到了。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}

/**
 * 成本的显示文案 —— **0 不等于免费**。
 *
 * 价格表 `src/lab/data/pricing.json` 现在只有一条 `deepseek/deepseek-flash`，
 * 本地 LM Studio 与自定义 provider 的 token 全都落 0。这时显示 `$0.00` 是错的：
 * 用户会以为「这么多调用居然是免费的」，而事实是「这个模型没有价格可查」。
 *
 * 放在这个 `.ts` 文件里是因为它同时被 KPI 带和两张表用，而 `.tsx` 里只允许
 * 导出组件（`react-refresh/only-export-components`，基线 10 warnings 不许加）；
 * 这一分区也只有五个文件可用，不为一个 3 行的纯函数再开一个。
 */
export function costText(
  costUsd: number,
  tokens: number,
  costSource?: "price_table" | "none"
): string {
  // 后端能明确说出「没有价格」时用更准的文案；旧快照没有这个字段，退回按金额判断。
  if (costSource === "none") {
    return "未收录价格"
  }
  if (costUsd === 0 && tokens > 0) {
    return "未计价"
  }
  return formatUsd(costUsd)
}
