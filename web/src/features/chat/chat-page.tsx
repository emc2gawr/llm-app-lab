/**
 * ① 对话页 —— 开放布局的聊天界面。
 *
 * 布局按「对话产品」的样子来（参考 LobeChat），不是运维控制台：
 * - 整页没有边框大盒子，对话区就是页面本身，内容居中一列（max-w-3xl）；
 * - 只有用户消息是灰底气泡，助手回答是正文（可选中、可换行、无边框）；
 * - 输入框常驻底部、浮起一层，不随消息滚走；
 * - 元信息压成一行小灰字，不占版面；
 * - 空对话时是**居中的 hero**（应用头像 + 一句话 + 输入框），不是一句
 *   「开始新的对话」—— 空态是第一印象，它该看起来像这个产品，而不是像
 *   「还没有数据」的后台表格。
 *
 * 输入框里的分工（参考 LobeChat 那一版的排布）：
 * 左边是次要动作（非流式，收进 ⋯ 菜单）；右边是**模型选择 + 发送**，
 * 发送键是实心圆形 —— 它是这一页唯一的主操作，该比别的东西都显眼。
 *
 * 两种发送方式都留着（交接文档 §8.1 要求）：圆形箭头 = 流式，⋯ 菜单里
 * 「非流式」= 一次性返回。这是唯一能当场对照「流式逐字到达 / 非流式一次给全」
 * 的地方，删掉任何一个这页就从对照实验退化成聊天框。两条路径都记用量。
 *
 * 流式路径的三个坑（都是踩过的）：
 * 1. `: ping` 心跳注释行必须跳过 —— `JSON.parse("ping")` 会抛；
 * 2. 请求号只在响应头 `X-Request-ID` 里，响应体全是 chunk；
 * 3. 中途停止要 `AbortController`，并保留已经收到的文本。
 *
 * **多会话（W6.5 补 3）**：左侧常驻一列会话，右侧还是原来那个聊天区。
 * 三条设计约束：
 * 1. **存档是尽力而为的**。`/v1/chat/completions` 从来不碰数据库，这页也不
 *    因为多了「保存」就变成「Postgres 没起就不能聊天」。所以保存挂在
 *    「空闲且有内容」这个条件上，失败只 toast 一次、照常继续聊。
 * 2. **保存是全量覆盖**，不是增量。一次对话几十条，重写远比重放便宜，
 *    而且天然幂等（同 id 重复 PUT 就是覆盖）。
 * 3. **会话 id 由前端生成**。不然「先聊两句、再决定保存」就得多一次往返。
 */

import { useEffect, useRef, useState } from "react"
import {
  ArrowUpIcon,
  BoxIcon,
  CheckIcon,
  CopyIcon,
  EllipsisIcon,
  HistoryIcon,
  RotateCcwIcon,
  SquareIcon,
  ZapIcon,
} from "lucide-react"

import { StateError } from "@/components/state"
import { Bubble, BubbleContent } from "@/components/ui/bubble"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import {
  ChatSessionList,
  ChatSessionSheet,
} from "@/features/chat/chat-session-list"
import { newConversationId, titleFromTurns } from "@/features/chat/chat-session"
import { ModelPicker } from "@/features/chat/model-picker"
import { useChat, type ChatTurn, type TurnMeta } from "@/features/chat/use-chat"
import { useChatSessions } from "@/features/chat/use-chat-sessions"
import { useModelCatalog } from "@/features/chat/use-model-catalog"
import { useAppState } from "@/lib/app-state"
import { MODEL_STORAGE_KEY, type ConversationSummary } from "@/lib/api"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { cn } from "cn"

const DEFAULT_PROMPT = "用一句话介绍你自己"

/** 空对话时贴在输入框上方的示例，点一下填进输入框。 */
const EXAMPLES = [
  DEFAULT_PROMPT,
  "把「今天天气不错」翻译成英文",
  "用三句话解释什么是 RAG",
]

export function ChatPage() {
  const { openSettings } = useAppState()
  const {
    state,
    turns,
    busy,
    sendStream,
    sendOnce,
    stop,
    rewindTo,
    replaceTurns,
  } = useChat()
  // 模型清单来自 /v1/models；拉不到不影响发消息（不选就走默认部署）。
  const catalog = useModelCatalog(MODEL_STORAGE_KEY)
  const sessions = useChatSessions()
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT)
  const listRef = useRef<HTMLDivElement | null>(null)
  /** 当前会话 id。空对话（还没发出第一条）时为 null。 */
  const [activeId, setActiveId] = useState<string | null>(null)
  /** 当前会话标题。用户改过名之后就别再拿首条提问覆盖它。 */
  const titleRef = useRef("")
  const [sheetOpen, setSheetOpen] = useState(false)

  // 新内容到达时贴住底部。这里只写 DOM（scrollTop），不 setState，
  // 所以不受 set-state-in-effect 那条 lint 影响。
  useEffect(() => {
    const node = listRef.current
    if (node) {
      node.scrollTop = node.scrollHeight
    }
  }, [turns])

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
    const title = titleRef.current || titleFromTurns(turns)
    titleRef.current = title
    void sessions.save(activeId, turns, {
      title,
      model: catalog.selected || null,
    })
  }, [busy, turns, activeId, catalog.selected, sessions])

  /**
   * 第一次发送时分配会话 id。
   *
   * 放在发送事件里而不是渲染期/effect 里：一是那条 lint，二是语义上「有人
   * 真的要发消息了才需要 id」——只打开页面、一个字都没发的人不该在库里留下
   * 一条空会话。
   */
  function ensureConversation(): string {
    if (activeId !== null) {
      return activeId
    }
    const id = newConversationId()
    setActiveId(id)
    return id
  }

  const selectedModel = catalog.selected
  const canSend = prompt.trim().length > 0 && !busy
  const sendingStream = state.phase === "sending" && state.mode === "stream"
  const sendingOnce = state.phase === "sending" && state.mode === "once"

  function submitStream() {
    if (!canSend) {
      return
    }
    ensureConversation()
    void sendStream(prompt, selectedModel)
    // 发出去就清空输入框：聊天产品的输入框是"待发"区域，不是历史记录。
    setPrompt("")
  }

  function submitOnce() {
    if (!canSend) {
      return
    }
    ensureConversation()
    void sendOnce(prompt, selectedModel)
    setPrompt("")
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    submitStream()
  }

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Cmd/Ctrl+Enter 发送：单独的 Enter 在 textarea 里应该换行。
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault()
      submitStream()
    }
  }

  /** 新建一通空对话：消息清空、id 归零、下次发送时再分配新 id。 */
  function startNewConversation() {
    replaceTurns([])
    setActiveId(null)
    titleRef.current = ""
    sessions.forgetFingerprint()
    setPrompt(DEFAULT_PROMPT)
    setSheetOpen(false)
  }

  /** 切到另一通历史对话。读失败就什么都不做（页面保留当前内容）。 */
  async function openConversation(session: ConversationSummary) {
    setSheetOpen(false)
    if (session.id === activeId) {
      return
    }
    const loaded = await sessions.load(session.id)
    if (loaded === null) {
      return
    }
    replaceTurns(loaded)
    setActiveId(session.id)
    // 用列表里的标题而不是首条提问：用户可能已经改过名。
    titleRef.current = session.title
    // 刚读进来的内容不该立刻被写回去（会白白顶高 updated_at、打乱列表顺序）。
    sessions.forgetFingerprint()
  }

  function handleDeleteSession(conversationId: string) {
    void sessions.remove(conversationId).then((ok) => {
      if (ok && conversationId === activeId) {
        // 删掉的正是当前这通：回到空对话，免得对着一个已经不存在的 id 继续聊
        // （那样每次保存都会 404）。
        startNewConversation()
      }
    })
  }

  function handleRenameSession(conversationId: string, title: string) {
    void sessions.rename(conversationId, title).then((ok) => {
      if (ok && conversationId === activeId) {
        titleRef.current = title
      }
    })
  }

  const sessionList = (
    <ChatSessionList
      state={sessions.state}
      activeId={activeId}
      loadingId={sessions.loadingId}
      savingId={sessions.savingId}
      onSelect={(conversationId) => {
        const found = findSession(sessions.state, conversationId)
        if (found) {
          void openConversation(found)
        }
      }}
      onCreate={startNewConversation}
      onRename={handleRenameSession}
      onDelete={handleDeleteSession}
      onRetry={sessions.refresh}
      className="min-h-0 flex-1"
    />
  )

  return (
    <div className="flex min-h-0 flex-1 gap-3">
      {/* 宽屏常驻列。窄屏收进 Sheet —— 390px 下再分一列出来，
          对话区只剩一百多像素，没法读。 */}
      <aside className="hidden w-56 shrink-0 flex-col md:flex">
        {sessionList}
      </aside>

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* 顶栏已经写着「对话」，视觉上不再重复标题；但页面对读屏软件要有 h1 */}
        <h1 className="sr-only">对话</h1>

        {/* 窄屏才需要这个话题入口；宽屏是左侧常驻列 */}
        <div className="flex items-center pb-1 md:hidden">
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            onClick={() => setSheetOpen(true)}
          >
            <HistoryIcon />
            话题
          </Button>
        </div>

        {/* 对话区：唯一会滚动的地方，内容居中一列 */}
        <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
          {turns.length === 0 ? (
            <EmptyState />
          ) : (
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 py-4">
              {turns.map((turn, index) => (
                <TurnRow
                  key={turn.id}
                  turn={turn}
                  isLast={index === turns.length - 1}
                  onRetry={() => {
                    // 重试 = 撤回这一轮再重发一遍。先截断到那条提问之前：
                    // 否则同一句话会在列表里出现两次，失败留下的空回复也会卡在中间。
                    const previous = turns[index - 1]
                    if (!previous || previous.role !== "user") {
                      return
                    }
                    rewindTo(index - 1)
                    void sendStream(previous.content, selectedModel)
                  }}
                  previousUser={
                    turns[index - 1]?.role === "user"
                      ? turns[index - 1].content
                      : null
                  }
                />
              ))}
            </div>
          )}
        </div>

        {/* 输入区：常驻底部 */}
        <div className="shrink-0 pt-2">
          <div className="mx-auto w-full max-w-3xl">
            {state.phase === "error" ? (
              <div className="pb-2">
                <StateError
                  error={state.error}
                  onRetry={submitStream}
                  onOpenToken={() => openSettings("token")}
                />
              </div>
            ) : null}

            {turns.length === 0 ? (
              <div className="flex flex-wrap items-center justify-center gap-1.5 pb-2">
                {EXAMPLES.map((text) => (
                  <Button
                    key={text}
                    type="button"
                    variant="outline"
                    size="sm"
                    className="text-muted-foreground"
                    onClick={() => setPrompt(text)}
                  >
                    {text}
                  </Button>
                ))}
              </div>
            ) : null}

            <form onSubmit={handleSubmit}>
              <div
                className={cn(
                  "rounded-2xl border bg-background p-2 shadow-xs",
                  "transition-colors focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/20"
                )}
              >
                <Textarea
                  value={prompt}
                  onChange={(event) => setPrompt(event.target.value)}
                  placeholder="输入消息，⌘/Ctrl + Enter 发送"
                  rows={1}
                  disabled={busy}
                  aria-label="提示词"
                  onKeyDown={handleKeyDown}
                  className={cn(
                    "max-h-40 min-h-11 resize-none border-0 bg-transparent px-2 py-2",
                    "shadow-none focus-visible:border-transparent focus-visible:ring-0"
                  )}
                />
                <div className="flex items-center gap-1.5 px-1 pt-1">
                  {/* 次要动作收进 ⋯：非流式是「对照实验」用的，不是每次都要点。
                      它留在这一页（交接文档 §8.1 要求），但不该和发送键抢位置。 */}
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        aria-label="更多发送方式"
                        title="更多发送方式"
                      >
                        <EllipsisIcon />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="start" className="w-52">
                      <DropdownMenuItem
                        disabled={!canSend}
                        onSelect={() => {
                          submitOnce()
                        }}
                      >
                        <ZapIcon />
                        非流式发送
                        {sendingOnce ? <Spinner className="ml-auto size-3" /> : null}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>

                  <span className="ml-auto text-muted-foreground text-xs tabular-nums">
                    {prompt.trim().length > 0 ? `${prompt.trim().length} 字` : ""}
                  </span>

                  <ModelPicker
                    catalog={catalog.state}
                    selected={selectedModel}
                    onSelect={catalog.setSelected}
                  />

                  {busy ? (
                    <Button
                      type="button"
                      variant="secondary"
                      size="icon-sm"
                      className="rounded-full"
                      onClick={stop}
                      aria-label="停止"
                      title="停止"
                    >
                      <SquareIcon />
                    </Button>
                  ) : (
                    <Button
                      type="submit"
                      size="icon-sm"
                      className="rounded-full"
                      disabled={!canSend}
                      aria-label="发送"
                      title="发送"
                    >
                      {sendingStream ? <Spinner /> : <ArrowUpIcon />}
                    </Button>
                  )}
                </div>
              </div>
            </form>
          </div>
        </div>
      </div>

      <ChatSessionSheet open={sheetOpen} onOpenChange={setSheetOpen}>
        {sessionList}
      </ChatSessionSheet>
    </div>
  )
}

/**
 * 空对话的样子：居中的头像 + 一句话 + 示例。
 *
 * 为什么不是一行「开始新的对话」：空态是第一印象，它会决定用户觉得这是
 * 「一个还没加载出来的后台页面」还是「一个可以马上开始的产品」。点开就有
 * 三段示例可点，比让他自己想第一句该问什么友好。
 *
 * `min-h-full grid place-items-center`：内容少时垂直居中，内容超高时（390px
 * 矮屏）仍然是正常的从顶部开始滚，不会被裁掉。
 */
function EmptyState() {
  return (
    <div className="grid min-h-full place-items-center px-2 py-8">
      <div className="flex max-w-md flex-col items-center gap-3 text-center">
        <div className="flex size-12 items-center justify-center rounded-2xl bg-primary text-primary-foreground">
          <BoxIcon className="size-6" />
        </div>
        <p className="font-medium text-lg">你好，我是 LLM App Lab</p>
        <p className="text-muted-foreground text-sm">
          从一个问题开始。下面随便点一句，或者直接输入你自己的。
        </p>
      </div>
    </div>
  )
}

/** 从列表状态里按 id 找一条。列表还没就绪时返回 null（点击无效但不会崩）。 */
function findSession(
  state: ReturnType<typeof useChatSessions>["state"],
  conversationId: string
): ConversationSummary | null {
  if (state.phase !== "ready") {
    return null
  }
  return state.sessions.find((item) => item.id === conversationId) ?? null
}

function TurnRow({
  turn,
  isLast,
  onRetry,
  previousUser,
}: {
  turn: ChatTurn
  isLast: boolean
  onRetry: () => void
  previousUser: string | null
}) {
  if (turn.role === "user") {
    return (
      <div className="flex justify-end">
        <Bubble variant="muted" align="end" className="max-w-[85%]">
          <BubbleContent>
            <span className="whitespace-pre-wrap">{turn.content}</span>
          </BubbleContent>
        </Bubble>
      </div>
    )
  }

  // 助手：就是正文，没有气泡；首字之前给个"正在输入"。
  const awaitingFirstToken = turn.content.length === 0
  return (
    <div className="flex flex-col gap-2">
      {awaitingFirstToken ? (
        <p className="flex items-center gap-1.5 text-muted-foreground text-sm">
          <Spinner className="size-3" />
          正在输入
        </p>
      ) : (
        <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">
          {turn.content}
        </p>
      )}

      {/* 操作行：和参考产品一样，图标一行、元信息下一行 */}
      <div className="flex items-center gap-0.5">
        <CopyAction text={turn.content} />
        {isLast && !awaitingFirstToken && previousUser ? (
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label="重试"
            title="重试"
            onClick={onRetry}
          >
            <RotateCcwIcon />
          </Button>
        ) : null}
      </div>
      {turn.meta ? <MetaLine meta={turn.meta} /> : null}
    </div>
  )
}

/** 复制按钮：点完变成对勾，1.5 秒复原。 */
function CopyAction({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => {
        setCopied(false)
      }, 1500)
    } catch {
      // 剪贴板不可用（非 https 或未授权）时静默失败，不打扰用户
    }
  }

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-xs"
      aria-label="复制"
      title="复制"
      disabled={text.length === 0}
      onClick={() => void handleCopy()}
    >
      {copied ? <CheckIcon /> : <CopyIcon />}
    </Button>
  )
}

/** 一行小灰字：方式 / 耗时 / 输出量 / 用量 / 模型。 */
function MetaLine({ meta }: { meta: TurnMeta }) {
  const parts: string[] = [meta.mode === "stream" ? "流式" : "非流式"]
  if (meta.incomplete) {
    // 半句话照常留在界面上（用户看得见断在哪），但要说明它没说完，
    // 而且它不会进下一轮的上下文 —— 见 use-chat.ts 的 buildHistory()。
    parts.push("已中断")
  }
  parts.push(`总耗时 ${formatMs(meta.latencyMs)}`)
  if (meta.chars !== undefined) {
    parts.push(`输出 ${formatInt(meta.chars)} 字`)
  }
  if (meta.usage) {
    parts.push(`${formatInt(meta.usage.total_tokens)} token`)
    parts.push(formatUsd(meta.usage.cost_usd))
  }
  if (meta.model) {
    parts.push(meta.model)
  }
  return (
    <p className="text-muted-foreground text-xs tabular-nums">
      {parts.join(" · ")}
    </p>
  )
}
