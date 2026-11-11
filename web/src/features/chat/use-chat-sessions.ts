/**
 * 对话页左侧「会话列表」的数据层。
 *
 * 三件事，都围绕一个原则：**存档坏了不能拖垮聊天**。
 *
 * - `useChat()` 管的是「这一轮怎么发出去」，它一个字都不碰数据库；
 * - 这个 hook 管的是「这些对话存在哪」，全部走 `/v1/chat/conversations`；
 * - 两者在页面里被拼在一起：发完一轮 → 尽力而为地存一次。
 *
 * 所以这里所有写操作都不抛异常，失败只 `toast` 一次（同一个故障连续失败
 * 不重复弹）。列表加载失败也不影响发消息 —— 侧栏显示一行「会话列表没读出来」，
 * 输入框照常能用。`/v1/chat/completions` 从来不需要 Postgres，这条性质必须保住。
 *
 * 局部更新而不是每次重新拉列表：保存返回的 `ConversationSummary` 就够更新这一行，
 * 重拉会让整个侧栏闪一次 loading，用户正在看的列表突然变空再变回来。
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
  /** 正在保存的会话 id。 */
  const [savingId, setSavingId] = useState<string | null>(null)

  /**
   * 上次成功保存的内容指纹。
   *
   * 两个用途，都是省掉一次无意义的 PUT：
   * 1. 打开一通历史对话时 `turns` 会被换成库里的内容，那个 effect 会再触发
   *    一次「空闲了就保存」——内容一模一样，没必要写；
   * 2. 重试、切模型这类不改变消息内容的操作，同样不该产生写入。
   *
   * 顺带还避免了「只是打开看一眼」把 `updated_at` 顶到最新、让列表顺序乱掉的
   * 副作用。
   */
  const lastSavedRef = useRef<string>("")
  /**
   * 正在飞行中的那次保存的指纹。
   *
   * 光有 `lastSavedRef` 不够：它只在**成功返回之后**才更新，于是请求飞行期间
   * 任何一次重渲染都会让保存 effect 认为「这份内容还没存过」，再发一条一模一样的
   * PUT。实测（后端访问日志）每次保存都成对出现，相隔 3-8 ms。
   *
   * 后果不只是白跑一趟：两条并发的「先删后插」会让后一条看不见前一条刚插入的
   * 行，消息在库里翻倍（界面上 4 条变 8 条）。后端已经用咨询锁把同 id 的保存
   * 串行化，这里是第一道闸 —— 根本不发第二次请求。
   */
  const pendingRef = useRef<string>("")
  /**
   * 保存失败的告警闸门。
   *
   * Postgres 没起的时候每一轮都会保存失败，逐轮弹「会话没能保存」会把错误
   * toast 变成背景噪音，用户反而看不见真正重要的那一条。只在「从成功到失败」
   * 的第一次弹，成功后重新上膛。
   */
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

  /**
   * 全量覆盖保存。返回是否成功。
   *
   * 内容没变就跳过（见 `lastSavedRef`），所以调用处可以放心地「每次空闲都调一次」，
   * 不需要自己判断「这次到底改没改」。
   */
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
