/** 「模型提供商」页的数据层：只读列表，写操作由表单发完再 `refresh()`；`discover*` 不碰 state；`discoverSaved` 的密钥留在服务端（只写不读），`discoverDraft` 拿表单未保存的值问一次、不落盘。 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  discoverDraftProviderModels,
  discoverProviderModels,
  fetchProviders,
  type DiscoverModelsResponse,
  type DraftDiscoverInput,
  type ProviderListResponse,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

export type ProvidersState =
  | { phase: "loading" }
  | { phase: "ready"; data: ProviderListResponse }
  | { phase: "error"; error: ApiError }

export function useProviders() {
  const { token, reportHealth } = useAppState()
  const [state, setState] = useState<ProvidersState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchProviders(controller.signal)
      .then((data) => {
        if (!cancelled) {
          setState({ phase: "ready", data })
          reportHealth({ ok: true })
        }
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
        // 只有 network_error 才改口侧栏：401 说明后端是活的，只是缺令牌。
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
      })

    return () => {
      cancelled = true
      controller.abort()
    }
    // token 变化要重拉：先填令牌再打开这一页时，第一次请求必然是 401。
  }, [nonce, token, reportHealth])

  const refresh = useCallback(() => {
    // 在事件回调里切 loading（不在 effect 里），点完立刻能看到"加载中"。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

/** 用**已保存的** provider 问上游模型（密钥不出服务端）；`error` 是上游说明，不是 HTTP 失败。 */
  const discoverSaved = useCallback(
    (providerId: string): Promise<DiscoverModelsResponse> =>
      discoverProviderModels(providerId),
    []
  )

  /** 用表单里还没保存的值去问。新增时唯一能用的办法（没有 id 可指）。 */
  const discoverDraft = useCallback(
    (input: DraftDiscoverInput): Promise<DiscoverModelsResponse> =>
      discoverDraftProviderModels(input),
    []
  )

  return { state, refresh, discoverSaved, discoverDraft }
}
