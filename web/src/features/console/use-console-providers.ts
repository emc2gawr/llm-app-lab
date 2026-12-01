/**
 * 渠道页数据：`/admin/providers` 必选（无 api_key 明文，只有 `has_key` / `key_hint`），
 * `/admin/balance` 旁路（拉不到降级 null）；不复用设置里的 `useProviders()`，控制台没有 `AppStateProvider`。
 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  discoverDraftProviderModels,
  discoverProviderModels,
  fetchBalanceOverview,
  fetchProviders,
  type BalanceOverview,
  type ProviderListResponse,
} from "@/lib/api"
import type {
  DiscoverDraft,
  DiscoverSaved,
} from "@/features/provider-form/use-provider-form"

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

  // 与设置页 `useProviders()` 同签名：表单 hook 只认这两个形状。
  const discoverSaved = useCallback<DiscoverSaved>(
    (providerId) => discoverProviderModels(providerId),
    []
  )
  const discoverDraft = useCallback<DiscoverDraft>(
    (input) => discoverDraftProviderModels(input),
    []
  )

  return { state, refresh, discoverSaved, discoverDraft }
}
