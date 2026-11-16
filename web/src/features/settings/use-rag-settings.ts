/**
 * 设置弹窗里「向量与精排」页的数据层。
 *
 * 骨架与 `use-providers.ts` 一致（三态 + `AbortController` + `aborted` 静默 +
 * 非 `ApiError` 包成 `network_error`），只有两处不同：
 *
 * 1. **写操作放在这里**。这一页没有「字段级错误」的归属：PUT 一次提交整份
 *    草稿，422 说的是「这份草稿哪里不对」，不属于某一个输入框；错误该显示在
 *    动作行旁边而不是塞进某个 `Field`。
 * 2. **`discover` 不进 state**（所以这个 hook 干脆不提供它，由分区自己调
 *    `discoverRagModels`）。理由同 `use-mcp-servers.ts` 头注释里的 probe：
 *    一次点击的结果只对那一次点击有意义，放进 state 会变成「上次探测过」的
 *    假实时状态，刷新页面还在。
 *
 * `save` / `clear` 成功时直接拿响应体替换 state，**不再补一次 `GET`**：PUT /
 * DELETE 的响应就是最新的完整状态（含 `index`）。多打一次 GET 只是多一个
 * RTT，而且在「刚保存完、库被别的进程动了」的时序里会闪一下（同
 * `lib/app-state.ts` 的 `applyWorkspace` 的理由）。
 */

import { useCallback, useEffect, useState } from "react"

import {
  ApiError,
  clearRagSettings,
  fetchRagSettings,
  saveRagSettings,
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

  /**
   * 提交一份草稿。成功时用响应体换掉 state 并把它返回给调用方 ——
   * 分区需要拿新值把本地 `draft` 重设成「服务端认可的那份」。
   * 失败时**不改 state**（列表不该因为一次表单提交失败变红），只向上抛。
   */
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

  /** 清掉全部覆盖、整份回落到 `.env`。语义见 `clearRagSettings` 的注释。 */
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

  return { state, refresh, save, clear, busy }
}
