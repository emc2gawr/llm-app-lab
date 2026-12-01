/**
 * 会话列表的数据层：全部走 `/v1/chat/conversations`，写失败只 toast 一次，存档坏了不拖垮聊天。
 */

import { useCallback, useEffect, useRef, useState } from "react"
import { toast } from "sonner"

import {
  ApiError,
  deleteConversation,
  fetchConversation,
  fetchConversations,
  renameConversation,
  saveConversation,
  type ConversationSummary,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { fromDetail, toSavePayload } from "@/features/chat/chat-session"
import type { ChatTurn } from "@/features/chat/use-chat"

export type SessionListState =
  | { phase: "loading" }
  | { phase: "ready"; sessions: ConversationSummary[] }
  | { phase: "error"; error: ApiError }

function asApiError(error: unknown, fallback: string): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  const message = error instanceof Error ? error.message : fallback
  return new ApiError("internal_error", message)
}

export function useChatSessions() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<SessionListState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  /** 正在读取全文的会话 id（列表里给它显示转圈）。 */
  const [loadingId, setLoadingId] = useState<string | null>(null)
  const [savingId, setSavingId] = useState<string | null>(null)

  /**
   * 上次成功保存的内容指纹：内容没变（切会话 / 重试 / 换模型）就不再 PUT，也不顶 `updated_at`。
   */
  const lastSavedRef = useRef<string>("")
  /**
   * 飞行中保存的指纹：只靠 `lastSavedRef` 会在请求期间重复 PUT，并发「先删后插」会让消息翻倍。
   */
  const pendingRef = useRef<string>("")
  /** 保存失败只在「从成功到失败」时弹一次，免得逐轮弹窗淹没真正的错误。 */
  const warnedRef = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchConversations(controller.signal)
      .then((payload) => {
        if (cancelled) {
          return
        }
        setState({ phase: "ready", sessions: payload.conversations })
        reportHealth({ ok: true })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        const apiError = asApiError(error, "会话列表加载失败")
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
    setNonce((current) => current + 1)
  }, [])

  /** 把一条摘要推到列表最前（保存/重命名之后 `updated_at` 一定是最大的）。 */
  const upsert = useCallback((summary: ConversationSummary) => {
    setState((current) => {
      if (current.phase !== "ready") {
        return current
      }
      const rest = current.sessions.filter((item) => item.id !== summary.id)
      return { phase: "ready", sessions: [summary, ...rest] }
    })
  }, [])

  /** 全量覆盖保存；内容没变就跳过（见 `lastSavedRef`），调用处可以每次空闲都调。 */
  const save = useCallback(
    async (
      conversationId: string,
      turns: ChatTurn[],
      options: { title: string; model: string | null }
    ): Promise<boolean> => {
      const payload = toSavePayload(turns, options)
      const fingerprint = `${conversationId}:${JSON.stringify(payload)}`
      if (lastSavedRef.current === fingerprint) {
        return true
      }
      // 同内容的请求已经在飞：直接当成功，别排第二条
      if (pendingRef.current === fingerprint) {
        return true
      }

      pendingRef.current = fingerprint
      setSavingId(conversationId)
      try {
        const summary = await saveConversation(conversationId, payload)
        lastSavedRef.current = fingerprint
        warnedRef.current = false
        upsert(summary)
        return true
      } catch (error) {
        // 失败了就得放开闸门：留着会骗下一轮「已经存过了」而跳过，内容真的丢
        pendingRef.current = ""
        const apiError = asApiError(error, "会话保存失败")
        if (apiError.code === "aborted") {
          return false
        }
        if (!warnedRef.current) {
          warnedRef.current = true
          toast.error(`会话没能保存：${apiError.displayMessage}`)
        }
        return false
      } finally {
        pendingRef.current = ""
        setSavingId(null)
      }
    },
    [upsert]
  )

  /** 读一通对话的全文。失败返回 null（页面保留当前内容，不顺带清空）。 */
  const load = useCallback(async (conversationId: string): Promise<ChatTurn[] | null> => {
    setLoadingId(conversationId)
    try {
      const detail = await fetchConversation(conversationId)
      return fromDetail(detail)
    } catch (error) {
      const apiError = asApiError(error, "会话读取失败")
      if (apiError.code !== "aborted") {
        toast.error(apiError.displayMessage)
      }
      return null
    } finally {
      setLoadingId(null)
    }
  }, [])

  const rename = useCallback(
    async (conversationId: string, title: string): Promise<boolean> => {
      const trimmed = title.trim()
      if (!trimmed) {
        return false
      }
      try {
        const summary = await renameConversation(conversationId, trimmed)
        upsert(summary)
        return true
      } catch (error) {
        const apiError = asApiError(error, "重命名失败")
        if (apiError.code !== "aborted") {
          toast.error(apiError.displayMessage)
        }
        return false
      }
    },
    [upsert]
  )

  const remove = useCallback(async (conversationId: string): Promise<boolean> => {
    try {
      await deleteConversation(conversationId)
      setState((current) => {
        if (current.phase !== "ready") {
          return current
        }
        return {
          phase: "ready",
          sessions: current.sessions.filter((item) => item.id !== conversationId),
        }
      })
      return true
    } catch (error) {
      const apiError = asApiError(error, "删除失败")
      if (apiError.code !== "aborted") {
        toast.error(apiError.displayMessage)
      }
      return false
    }
  }, [])

  /** 新建（或切换）会话时清掉指纹，让下一次保存一定落盘。 */
  const forgetFingerprint = useCallback(() => {
    lastSavedRef.current = ""
    pendingRef.current = ""
  }, [])

  return {
    state,
    refresh,
    save,
    load,
    rename,
    remove,
    forgetFingerprint,
    loadingId,
    savingId,
  }
}
