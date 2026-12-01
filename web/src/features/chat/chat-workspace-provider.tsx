/**
 * 对话工作区的状态持有者：拼起 `useChat` / `useChatSessions` / `useModelCatalog`，空闲且空闲时尽力存一次。
 */

import { useCallback, useEffect, useMemo, useState } from "react"

import {
  ChatWorkspaceContext,
  type ChatWorkspaceValue,
} from "@/features/chat/chat-workspace-context"
import { newConversationId, titleFromTurns } from "@/features/chat/chat-session"
import { useChat } from "@/features/chat/use-chat"
import { useChatSessions } from "@/features/chat/use-chat-sessions"
import { useModelCatalog } from "@/features/chat/use-model-catalog"
import { MODEL_STORAGE_KEY, type ConversationSummary } from "@/lib/api"

const DEFAULT_DRAFT = ""

export function ChatWorkspaceProvider({
  children,
  onOpenChat,
}: {
  children: React.ReactNode
  /** 切到对话页。在别的页面点侧栏里的话题时要用。 */
  onOpenChat: () => void
}) {
  const {
    state,
    turns,
    todos,
    busy,
    sendStream,
    sendAgent,
    sendOnce,
    pendingApprovals,
    answeringId,
    answerApproval,
    stop,
    rewindTo,
    replaceTurns,
  } = useChat()
  const sessions = useChatSessions()
  const catalog = useModelCatalog(MODEL_STORAGE_KEY)

  const [draft, setDraft] = useState(DEFAULT_DRAFT)
  /** 工具（Agent）模式开关，默认关；不持久化是刻意的成本默认值。 */
  const [agentEnabled, setAgentEnabled] = useState(false)
  const [activeId, setActiveId] = useState<string | null>(null)
  /**
   * 用户定的标题；空串 = 按首条提问自动生成。用 state 而非 ref：`activeTitle` 要在渲染期读。
   */
  const [titleOverride, setTitleOverride] = useState("")

  /**
   * 空闲且有内容就存一次：按 `busy` 而不是 `turns` 触发，否则流式期间每帧一个 PUT。
   */
  useEffect(() => {
    if (busy || turns.length === 0 || activeId === null) {
      return
    }
    void sessions.save(activeId, turns, {
      title: titleOverride || titleFromTurns(turns),
      model: catalog.selected || null,
    })
  }, [busy, turns, activeId, titleOverride, catalog.selected, sessions])

  /**
   * 第一次发送时分配会话 id：放在发送事件里而不是渲染期/effect 里（`set-state-in-effect`），也避免留下空会话。
   */
  const ensureConversation = useCallback((): string => {
    if (activeId !== null) {
      return activeId
    }
    const id = newConversationId()
    setActiveId(id)
    return id
  }, [activeId])

  const trimmed = draft.trim()
  const canSend = trimmed.length > 0 && !busy

  /**
   * 底层发送：不读草稿，直接发给定文本。`agent` 由调用方传入，重试才能沿用原消息的方式。
   */
  const fireStream = useCallback(
    (text: string, agent: boolean) => {
      ensureConversation()
      if (agent) {
        void sendAgent(text, catalog.selected)
      } else {
        void sendStream(text, catalog.selected)
      }
      onOpenChat()
    },
    [ensureConversation, sendAgent, sendStream, catalog.selected, onOpenChat]
  )

  const submitStream = useCallback(() => {
    if (!trimmed || busy) {
      return
    }
    fireStream(trimmed, agentEnabled)
    // 发出去就清空输入框：聊天产品的输入框是「待发」区域，不是历史记录。
    setDraft("")
  }, [trimmed, busy, fireStream, agentEnabled])

  const submitOnce = useCallback(() => {
    if (!trimmed || busy) {
      return
    }
    ensureConversation()
    void sendOnce(trimmed, catalog.selected)
    setDraft("")
    onOpenChat()
  }, [
    trimmed,
    busy,
    ensureConversation,
    sendOnce,
    catalog.selected,
    onOpenChat,
  ])

  /** 重试用：不发草稿、不清草稿（重试时草稿是空的，走 `submitStream` 会什么都不做）。 */
  const retryStream = useCallback(
    (text: string, agent = agentEnabled) => {
      if (busy) {
        return
      }
      fireStream(text, agent)
    },
    [busy, fireStream, agentEnabled]
  )

  /** 新建一通空对话：消息清空、id 归零、下次发送时再分配新 id。 */
  const startNew = useCallback(() => {
    replaceTurns([])
    setActiveId(null)
    setTitleOverride("")
    sessions.forgetFingerprint()
    setDraft(DEFAULT_DRAFT)
    onOpenChat()
  }, [replaceTurns, sessions, onOpenChat])

  /** 切到另一通历史对话。读失败就什么都不做（页面保留当前内容）。 */
  const openSession = useCallback(
    (session: ConversationSummary) => {
      onOpenChat()
      if (session.id === activeId) {
        return
      }
      void sessions.load(session.id).then((loaded) => {
        if (loaded === null) {
          return
        }
        replaceTurns(loaded)
        setActiveId(session.id)
        // 用列表里的标题而不是首条提问：用户可能已经改过名。
        setTitleOverride(session.title)
        // 刚读进来的内容不该立刻被写回去（会白白顶高 updated_at、打乱列表顺序）。
        sessions.forgetFingerprint()
      })
    },
    [activeId, onOpenChat, replaceTurns, sessions]
  )

  const deleteSession = useCallback(
    (conversationId: string) => {
      void sessions.remove(conversationId).then((ok) => {
        if (ok && conversationId === activeId) {
          // 删掉的正是当前这通：回到空对话，否则每次保存都会 404。
          replaceTurns([])
          setActiveId(null)
          setTitleOverride("")
          sessions.forgetFingerprint()
        }
      })
    },
    [activeId, replaceTurns, sessions]
  )

  const renameSession = useCallback(
    (conversationId: string, title: string) => {
      void sessions.rename(conversationId, title).then((ok) => {
        if (ok && conversationId === activeId) {
          setTitleOverride(title)
        }
      })
    },
    [activeId, sessions]
  )

  // 列表里有就用列表的，否则用本地记住的；两处都没有就是空对话。
  const activeTitle =
    activeId !== null && sessions.state.phase === "ready"
      ? (sessions.state.sessions.find((item) => item.id === activeId)?.title ??
        titleOverride)
      : titleOverride

  const value = useMemo<ChatWorkspaceValue>(
    () => ({
      state,
      turns,
      todos,
      busy,
      sendingOnce: state.phase === "sending" && state.mode === "once",
      draft,
      setDraft,
      canSend,
      selectedModel: catalog.selected,
      setSelectedModel: catalog.setSelected,
      catalog: catalog.state,
      agentEnabled,
      setAgentEnabled,
      submitStream,
      submitOnce,
      retryStream,
      pendingApprovals,
      answeringId,
      answerApproval,
      stop,
      rewindTo,
      sessions: sessions.state,
      loadingId: sessions.loadingId,
      savingId: sessions.savingId,
      activeId,
      activeTitle,
      startNew,
      openSession,
      renameSession,
      deleteSession,
      refreshSessions: sessions.refresh,
    }),
    [
      state,
      turns,
      todos,
      busy,
      draft,
      canSend,
      catalog.selected,
      catalog.setSelected,
      catalog.state,
      agentEnabled,
      setAgentEnabled,
      submitStream,
      submitOnce,
      retryStream,
      pendingApprovals,
      answeringId,
      answerApproval,
      stop,
      rewindTo,
      sessions.state,
      sessions.loadingId,
      sessions.savingId,
      activeId,
      activeTitle,
      startNew,
      openSession,
      renameSession,
      deleteSession,
      sessions.refresh,
    ]
  )

  return (
    <ChatWorkspaceContext.Provider value={value}>
      {children}
    </ChatWorkspaceContext.Provider>
  )
}
