/** 索引与精排的当前配置（只读）；失败只影响这条说明、不挡住检索，空状态下也能回答「向量是谁算的」。 */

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
