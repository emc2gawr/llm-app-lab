/**
 * 对话工作区的共享状态契约。
 *
 * 为什么要有这一层（**W6.5 补 4 的结构性改动**）：会话列表原来放在对话页
 * 自己的左列里，那是「一页里的一列」。改成放进主导航侧栏之后，它和聊天区
 * 分属两棵不同的子树（`App.tsx` 里 `<AppSidebar />` 与 `<SidebarInset />`
 * 是兄弟），两边都要读「当前是哪通对话、怎么切」，`useState` 就再也关不住
 * 了 —— 只能提到它们共同的祖先上。
 *
 * 这也顺带解决了三个原本别扭的地方：
 * 1. 在别的页面点时话题，得先跳回对话页 —— `onOpenChat` 是唯一知道这件事的
 *    地方，由 provider 统一调；
 * 2. 「新建话题」在侧栏、清空消息区在页面，两处必须同时生效；
 * 3. 自动保存的 effect 要同时看「消息是否还在流式输出」（页面）与「是否换了
 *    一个话题」（侧栏点击），放在任一侧都会漏事件。
 *
 * 与 `rag-workspace-context.ts` 同一个模式：**context 与 hook 放这个文件，
 * Provider 放另一个文件**。本仓 oxlint 开了
 * `react-refresh/only-export-components`，一个文件同时导出组件和非组件会
 * 新增 warning（基线 6 条全是第三方文件的，多一条就是回归）。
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
  /** 这一轮请求的状态机（idle / sending / streaming / error）。 */
  state: ChatState
  /** 界面上的消息列表。权威副本在 `use-chat.ts` 的 `turnsRef`。 */
  turns: ChatTurn[]
  /** 正在发请求（流式或非流式）。 */
  busy: boolean
  /** 非流式请求正在进行 —— 「更多发送方式」菜单里那项要显示转圈。 */
  sendingOnce: boolean
  /** 输入框草稿。提到这里是为了「开启新话题」能从侧栏把它一起清掉。 */
  draft: string
  setDraft: (next: string) => void
  /** 有内容且不忙，才能发。 */
  canSend: boolean
  /** 当前选中的模型 id；空串 = 走默认部署。 */
  selectedModel: string
  setSelectedModel: (next: string) => void
  /**
   * 工具（Agent）模式开关。
   *
   * 状态放在 workspace 而不是 `useChat()` 里：它要在**两处**同时被读到 ——
   * 输入框工具栏（渲染开关本身）、发送动作（决定走哪个端点），而
   * `useChat()` 只管一轮请求的生命周期，不持有「用户的偏好」。
   *
   * 不做持久化（不写 localStorage）：Agent 模式每问一次要多花几倍 token，
   * 而用户下次打开页面时多半是在问一件不需要工具的小事。默认关、每次显式开，
   * 是成本更可控的默认值。
   */
  agentEnabled: boolean
  setAgentEnabled: (next: boolean) => void
  /** 模型目录的三态，给 `ModelPicker` 用。 */
  catalog: ModelCatalogState
  /** 发草稿内容（流式）。 */
  submitStream: () => void
  /** 发草稿内容（非流式）。 */
  submitOnce: () => void
  /**
   * 把指定文本当作新的提问再发一次（流式）。
   *
   * 只给「重试」用：那时光标在历史消息上，输入框草稿是空的（发送后已清空），
   * 走 `submitStream()` 会什么都不发。
   *
   * `agent` 显式传，不读当前开关：重试必须沿用这条消息**原来的**方式，
   * 否则用户改了开关再点重试，两次结果就不可比了。不传时退回当前开关值。
   */
  retryStream: (text: string, agent?: boolean) => void
  stop: () => void
  /**
   * 正在等用户答复的写操作审批。
   *
   * 正常情况下最多一张（后端一步里只串行执行工具），但用数组是因为
   * "理论上只会有一张"这种假设一旦破了，界面上少显示一张就是静默丢事件。
   */
  pendingApprovals: PendingApproval[]
  /** 正在提交答复的审批 id；没有提交中的就是 null。 */
  answeringId: string | null
  /** 答复一张审批卡。 */
  answerApproval: (
    approvalId: string,
    decision: "allowed-once" | "rejected"
  ) => void
  /** 撤回最后若干条消息，用于「重试」。 */
  rewindTo: (count: number) => void
  /**
   * 当前该显示在输入框上方的待办清单。空数组表示没有清单（面板整个不渲染）。
   *
   * 从最后一条带清单的助手消息里取（见 `use-chat.ts` 的派生逻辑），所以
   * 它反映的是**这一轮**的进度，不是"历史上所有待办"。
   */
  todos: AgentTodoItem[]

  /** 会话列表三态。 */
  sessions: SessionListState
  /** 正在读取全文的会话 id（列表里给它转圈）。 */
  loadingId: string | null
  /** 正在保存的会话 id。 */
  savingId: string | null
  /** 当前会话 id；还没发出第一条消息时为 null。 */
  activeId: string | null
  /** 当前会话标题（列表里有就用列表的，否则空串）。 */
  activeTitle: string
  /** 新建一通空对话。会切到对话页并清空输入框。 */
  startNew: () => void
  /** 切到某通历史对话。读取失败时保持当前内容不动。 */
  openSession: (session: ConversationSummary) => void
  renameSession: (conversationId: string, title: string) => void
  deleteSession: (conversationId: string) => void
  refreshSessions: () => void
}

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
