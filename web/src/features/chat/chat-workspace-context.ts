/**
 * 对话工作区的共享状态契约：会话列表在侧栏、聊天区在页面，两棵子树共享同一份状态。
 */

import { createContext, useContext } from "react"

import type { ModelCatalogState } from "@/features/chat/use-model-catalog"
import type {
  ChatState,
  ChatTurn,
  PendingApproval,
} from "@/features/chat/use-chat"
import type { SessionListState } from "@/features/chat/use-chat-sessions"
import type { AgentTodoItem, ConversationSummary } from "@/lib/api"

export type ChatWorkspaceValue = {
  state: ChatState
  /** 界面消息列表；权威副本在 `use-chat.ts` 的 `turnsRef`。 */
  turns: ChatTurn[]
  busy: boolean
  /** 非流式请求进行中（与 `busy` 区分）。 */
  sendingOnce: boolean
  /** 输入框草稿；提到这里是为了从侧栏新建话题时也能清掉。 */
  draft: string
  setDraft: (next: string) => void
  /** 有内容且不忙。 */
  canSend: boolean
  /** 当前模型 id；空串 = 默认部署。 */
  selectedModel: string
  setSelectedModel: (next: string) => void
  /** 工具（Agent）模式开关；不持久化、默认关（每问一次多花几倍 token）。 */
  agentEnabled: boolean
  setAgentEnabled: (next: boolean) => void
  catalog: ModelCatalogState
  /** 发草稿内容（流式）。 */
  submitStream: () => void
  /** 发草稿内容（非流式）。 */
  submitOnce: () => void
  /**
   * 把指定文本当新提问重发（流式）；`agent` 显式传，重试沿用原消息的方式才可比。
   */
  retryStream: (text: string, agent?: boolean) => void
  stop: () => void
  /** 待答复的写操作审批；理论上最多一张，用数组以免假设破了时静默丢事件。 */
  pendingApprovals: PendingApproval[]
  /** 正在提交答复的审批 id；无则 null。 */
  answeringId: string | null
  answerApproval: (
    approvalId: string,
    decision: "allowed-once" | "rejected"
  ) => void
  /** 撤回最后若干条消息，用于「重试」。 */
  rewindTo: (count: number) => void
  /** 输入框上方的待办清单；取自最后一条带清单的助手消息，空数组表示不渲染面板。 */
  todos: AgentTodoItem[]

  sessions: SessionListState
  /** 正在读取全文的会话 id（列表转圈）。 */
  loadingId: string | null
  savingId: string | null
  /** 当前会话 id；还没发出第一条消息时为 null。 */
  activeId: string | null
  /** 当前会话标题（列表里有就用列表的，否则空串）。 */
  activeTitle: string
  /** 新建空对话：切到对话页并清空输入框。 */
  startNew: () => void
  /** 切到某通历史对话；读取失败时保持当前内容不动。 */
  openSession: (session: ConversationSummary) => void
  renameSession: (conversationId: string, title: string) => void
  deleteSession: (conversationId: string) => void
  refreshSessions: () => void
}

// context/hook 与 Provider 分文件：react-refresh/only-export-components 会新增 warning。
export const ChatWorkspaceContext = createContext<ChatWorkspaceValue | null>(
  null
)

export function useChatWorkspace(): ChatWorkspaceValue {
  const value = useContext(ChatWorkspaceContext)
  if (value === null) {
    throw new Error("useChatWorkspace 必须在 <ChatWorkspaceProvider> 内部使用")
  }
  return value
}
