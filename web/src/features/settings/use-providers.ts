/**
 * 设置抽屉里「模型提供商」页的数据层。
 *
 * 只有一个读接口（`GET /admin/providers`），写操作由表单自己发、发完调 `refresh()`。
 * 为什么不让这个 hook 也管增删改：/`provider-form` 的失败要显示在表单里（字段级），
 * 而列表的失败要显示在列表里，两者的错误归属不同，混进一个 state 就会
 * 「表单报错把整张列表换成一个红框」。
 */

import { useCallback, useEffect, useState } from "react"

import { useAppState } from "@/lib/app-state"
import { ApiError, fetchProviders, type ProviderListResponse } from "@/lib/api"

export type ProvidersState =
  | { phase: "loading" }
  | { phase: "ready"; data: ProviderListResponse }
  | { phase: "error"; error: ApiError }

export function useProviders() {
  const { token } = useAppState()
  const [state, setState] = useState<ProvidersState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchProviders(controller.signal)
      .then((data) => {
        if (!cancelled) {
          setState({ phase: "ready", data })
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
    // token 变化要重拉：先填令牌再打开这一页时，第一次请求必然是 401。
  }, [nonce, token])

  const refresh = useCallback(() => {
    // 在事件回调里切 loading（不在 effect 里），点完立刻能看到"加载中"。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
