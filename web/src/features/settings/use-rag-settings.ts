/** 「向量与精排」页的数据层：写操作放这里（422 属于整份草稿而非某个字段）；`discover` 不进 state；`save` / `clear` 成功时直接用响应体替换 state，不再补 GET。 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  cancelRagReindex,
  clearRagSettings,
  fetchRagReindex,
  fetchRagSettings,
  saveRagSettings,
  startRagReindex,
  type RagReindexStatus,
  type RagSettingsInput,
  type RagSettingsResponse,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

export type RagSettingsState =
  | { phase: "loading" }
  | { phase: "ready"; data: RagSettingsResponse }
  | { phase: "error"; error: ApiError }

export function useRagSettings() {
  const { token, reportHealth } = useAppState()
  // 初值即 loading，effect 里不再同步 setState（`react(set-state-in-effect)`）。
  const [state, setState] = useState<RagSettingsState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  /** 有 PUT/DELETE 在飞。用来禁用按钮，防止连点提交两份草稿。 */
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchRagSettings(controller.signal)
      .then((data) => {
        if (cancelled) {
          return
        }
        setState({ phase: "ready", data })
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
        // 只有 network_error 才改口侧栏：401 说明后端是活的，只是缺 token。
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
    // 在事件回调里切 loading（不在 effect 里），点完立刻能看到骨架屏。
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

/** 提交草稿：成功用响应体换 state 并返回给调用方；失败不改 state，只向上抛。 */
  const save = useCallback(
    async (input: RagSettingsInput): Promise<RagSettingsResponse> => {
      setBusy(true)
      try {
        const data = await saveRagSettings(input)
        setState({ phase: "ready", data })
        return data
      } finally {
        setBusy(false)
      }
    },
    []
  )

  /** 清掉全部覆盖，整份回落到 `.env`。 */
  const clear = useCallback(async (): Promise<RagSettingsResponse> => {
    setBusy(true)
    try {
      const data = await clearRagSettings()
      setState({ phase: "ready", data })
      return data
    } finally {
      setBusy(false)
    }
  }, [])

  /** 重灌进度：进页面先读一次，`running` 期间 1.2s 轮询，跑完自动停。 */
  const [reindex, setReindex] = useState<RagReindexStatus | null>(null)
  const [reindexBusy, setReindexBusy] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetchRagReindex()
      .then((status) => {
        if (!cancelled) {
          setReindex(status)
        }
      })
      .catch(() => {
        // 读不到就当没跑过；点按钮时会把真实错误报出来。
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (reindex?.state !== "running") {
      return
    }
    const timer = window.setInterval(() => {
      fetchRagReindex()
        .then(setReindex)
        .catch(() => {
          // 单次轮询失败不打断界面。
        })
    }, 1200)
    return () => {
      window.clearInterval(timer)
    }
  }, [reindex?.state])

  // 重灌结束后静默刷新一次设置：stale/fresh 变了，但不闪骨架屏。
  useEffect(() => {
    if (reindex?.state !== "done") {
      return
    }
    fetchRagSettings()
      .then((data) => {
        setState({ phase: "ready", data })
      })
      .catch(() => {
        // 刷新失败不影响「重灌完成」这件事本身。
      })
  }, [reindex?.state])

  const startReindex = useCallback(async (): Promise<RagReindexStatus> => {
    setReindexBusy(true)
    try {
      const status = await startRagReindex()
      setReindex(status)
      return status
    } finally {
      setReindexBusy(false)
    }
  }, [])

  const cancelReindex = useCallback(async (): Promise<RagReindexStatus> => {
    setReindexBusy(true)
    try {
      const status = await cancelRagReindex()
      setReindex(status)
      return status
    } finally {
      setReindexBusy(false)
    }
  }, [])

  return {
    state,
    refresh,
    save,
    clear,
    busy,
    reindex,
    reindexBusy,
    startReindex,
    cancelReindex,
  }
}
