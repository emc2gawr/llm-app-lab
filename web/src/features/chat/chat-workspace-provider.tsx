/**
 * 对话工作区的状态持有者。
 *
 * 挂载位置在 `App.tsx` 里，**包住侧栏与内容区**（`SidebarProvider` 内部、
 * 两个兄弟节点之外）。原因见 `chat-workspace-context.ts` 的注释：会话列表搬进
 * 侧栏之后，「当前是哪通对话」横跨了两棵互不相邻的子树。
 *
 * 这个文件把三份状态拼在一起，它们各自有独立的生命周期：
 * - `useChat()` —— 这一轮怎么发出去（流式 / 非流式），不碰数据库；
 * - `useChatSessions()` —— 这些对话存在哪，全部走 `/v1/chat/conversations`；
 * - `useModelCatalog()` —— 模型清单来自 `/v1/models`，拉不到也不影响发消息。
 *
 * 拼接规则只有一条：**发完一轮，空闲且有内容时尽力而为地存一次**。
 * `/v1/chat/completions` 从来不需要 Postgres，这条性质必须保住 —— 所以保存
 * 失败只 toast 一次（`use-chat-sessions.ts` 里有闸门），聊天照常继续。
 *
 * 标题用 `titleOverride` 这个 state 而不是 ref：
 * - 它只在这几处被写：用户改名（`renameSession` 成功）、切到历史对话
 *   （`openSession` 用列表里的标题）、新建/删除对话（清空）；
 * - 保存时优先用它，否则按首条提问生成 —— 这样**用户改过的名字不会被自动
 *   标题覆盖**（`titleFromTurns` 每次保存都会重算，是它想要覆盖的）。
 * - 不用 ref 是因为 `activeTitle` 要在渲染期读它（`react(refs)` 这条 lint
 *   明确禁止渲染期访问 `ref.current`），而它本来就不需要「不触发重渲染」
 *   这个 ref 特性 —— 标题变了本来就应该重渲染。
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

/**
 * 新建对话时的草稿：**空的**。
 *
 * 早先这里预填了一句「用一句话介绍你自己」，看起来像已经帮你写好问题了，
 * 代价是输入框里显出一段正文、下方计数器写着「9 字」、发送键亮着 —— 用户
 * 会以为这是他自己打的字。参考图（LobeChat）的空态是纯 placeholder，示例
 * 放在输入框上方单独一排按钮里，点一下才填进来。改成一致。
 */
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
  /**
   * 工具（Agent）模式开关，默认关。
   *
   * 见 context 里的说明：不持久化是刻意的成本默认值。放在这里而不是
   * `useChat()` 里，因为它描述的是「用户这次想怎么问」，不是「这一轮在干嘛」。
   */
  const [agentEnabled, setAgentEnabled] = useState(false)
  /** 当前会话 id。空对话（还没发出第一条）时为 null。 */
  const [activeId, setActiveId] = useState<string | null>(null)
  /**
   * 用户亲自定的标题（改名、或从历史里读出来的那个）。
   *
   * 空串表示「没定过，按首条提问自动生成」。存在的理由只有一个：保存 effect
   * 里每次都拿 `titleFromTurns(turns)` 当标题，那会把用户改过的名字冲掉。
   * 切换到另一通对话时清空重设 —— 否则上一通的标题会跟着飘过来。
   */
  const [titleOverride, setTitleOverride] = useState("")

  /**
   * 空闲且有内容就存一次。
   *
   * 依赖 `busy` 而不是只依赖 `turns`：流式过程中 `turns` 每收到一个字就变一次，
   * 按 `turns` 存会变成每帧一个 PUT。等它停下来再存。
   *
   * 内容没变时 `sessions.save` 自己会跳过（内部比对指纹），所以这个 effect
   * 可以放心地在「切模型」「重试」这类不改变内容的操作后重复触发。
   *
   * **会话 id 在发送时分配**（见 `ensureConversation`），不在这里分配 ——
   * 在 effect 里 `setActiveId` 会多触发一轮渲染，那条 lint
   * （`react(set-state-in-effect)`）是硬规则，基线只有 6 条 warning 且都在
   * 第三方文件里，多一条就是回归。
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
   * 第一次发送时分配会话 id。
   *
   * 放在发送事件里而不是渲染期/effect 里：一是那条 lint，二是语义上「有人
   * 真的要发消息了才需要 id」—— 只打开页面、一个字都没发的人不该在库里留下
   * 一条空会话。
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
   * 底层发送：不读草稿，直接发给定文本。三个入口共用。
   *
   * `agent` 由调用方显式传入而不是在这里读 `agentEnabled`：重试（`retryStream`）
   * 时必须沿用**原来那条消息**的方式重跑。如果在这里现读开关，用户改了开关
   * 再点重试，就会用另一种方式重跑同一句提问，两次结果不可比 —— 而这正是
   * 「重试」这个按钮存在的意义。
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

  /**
   * 重试用。与 `submitStream` 的区别是：不发草稿、不清草稿。
   *
   * 重试时草稿是空的（上一次发送就清掉了），走 `submitStream` 会什么都不做。
   */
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
          // 删掉的正是当前这通：回到空对话，免得对着一个已经不存在的 id 继续聊
          // （那样每次保存都会 404）。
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

  // 列表里有就用列表的（保存/改名回包会把它推到最前并更新 title），
  // 否则用本地记住的那个。两处都没有就是空对话。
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
