/**
 * 设置弹窗里「模型提供商」页的数据层。
 *
 * 只有一个读接口（`GET /admin/providers`），写操作由表单自己发、发完调
 * `refresh()`。为什么不让这个 hook 也管增删改：表单的失败要显示在表单里
 * （字段级），而列表的失败要显示在列表里，两者的错误归属不同，混进一个
 * state 就会「表单报错把整张列表换成一个红框」。
 *
 * 两个 `discover*` 是例外：它们**发请求但不碰 state**，直接把结果返给调用方。
 * 理由抄 `use-mcp-servers.ts` 头注释里的 probe：一次点击的结果只对那一次点击
 * 有意义，放进 state 就变成「上次探测过」的假实时状态，切回来还在。
 *
 * `discoverSaved` 与 `discoverDraft` 的区别只在于「密钥在哪」：
 * - `discoverSaved(id)` 走已存的 provider，密钥留在服务端（只写不读的直接后果）；
 * - `discoverDraft({ base_url, protocol, api_key })` 拿表单里还没保存的值去问，
 *   所以用户能在**点创建之前**就看到上游有哪些模型。密钥随请求发一次、不落盘。
 */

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

  /**
   * 用**已保存的** provider 去问上游有哪些模型（密钥不出服务端）。
   * `error` 字段是上游给的说明（连不上、404…），不是 HTTP 层的失败。
   */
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
