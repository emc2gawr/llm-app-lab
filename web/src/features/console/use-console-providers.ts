/**
 * 渠道页的数据接到哪。
 *
 * 设置里的 `useProviders()` 不能用：它从 `AppStateProvider` 拿 token 和
 * `reportHealth`，控制台是独立入口，没有那个 Provider。
 * `lib/api.ts` 的取数函数本身不依赖 app-state（token 直接读 localStorage），
 * 所以这里只是重写「并行取 + 分类处理 + 可取消」那层骨架。
 *
 * 两个接口分工：
 * - `GET /admin/providers`：必选，渠道清单（**没有 api_key 明文**，只有 `has_key` / `key_hint`）。
 * - `GET /admin/balance`：旁路，余额概览（读本地样本，不打外部账单接口）。
 *   拉不到就降级成 null，渠道列表照常显示 —— 余额是「有更好」的信息。
 *
 * 注意：这一页**只读**。增删改渠道与「模型发现」都在 P2 的表单里做，
 * 这里不放写操作，也就不需要跟表单共用状态。
 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  fetchBalanceOverview,
  fetchProviders,
  type BalanceOverview,
  type ProviderListResponse,
} from "@/lib/api"

export type ProvidersData = {
  providers: ProviderListResponse
  /** `null` = 这次没拉到（旁路）。 */
  balance: BalanceOverview | null
}

export type ProvidersState =
  | { phase: "loading" }
  | { phase: "ready"; data: ProvidersData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

export function useConsoleProviders() {
  const [state, setState] = useState<ProvidersState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchProviders(controller.signal),
      fetchBalanceOverview(controller.signal).catch(() => null),
    ])
      .then(([providers, balance]) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ready",
          data: { providers, balance },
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
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
