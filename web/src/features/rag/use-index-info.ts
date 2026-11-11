/**
 * 索引与精排的当前配置（只读）。
 *
 * 为什么单独一个 hook 而不是复用 `useSearch` 的响应：`SearchResponse` 里的
 * `model` / `dim` 只有在「真的检索了一次」之后才有值，而检索页在空状态下
 * 也要能回答「你现在的向量是谁算的」—— 用户正是在还没检索的时候问这个。
 *
 * 三态与 `use-ops-data.ts` 同一套骨架：初始 loading、AbortController、
 * `aborted` 静默返回、`network_error` 上报健康度。失败不挡住检索本身：
 * 这是一条说明性信息，拿不到就只是不显示。
 */

import { useCallback, useEffect, useState } from "react"

import { useAppState } from "@/lib/app-state"
import { ApiError, fetchIndexInfo, type IndexInfoResponse } from "@/lib/api"

export type IndexInfoState =
  | { phase: "loading" }
  | { phase: "ready"; data: IndexInfoResponse }
  | { phase: "error"; error: ApiError }

export function useIndexInfo() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<IndexInfoState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchIndexInfo(controller.signal)
      .then((data) => {
        if (cancelled) {
          return
        }
        setState({ phase: "ready", data })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        const apiError =
          error instanceof ApiError
            ? error
            : new ApiError("network_error", "无法连接到后端服务")
        if (apiError.code === "aborted") {
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce, reportHealth])

  const refresh = useCallback(() => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  return { state, refresh }
}
