/**
 * ① 对话页 —— 开放布局的聊天界面。
 *
 * 布局按「对话产品」的样子来（参考 LobeChat），不是运维控制台：
 * - 整页没有边框大盒子，对话区就是页面本身，内容居中一列（max-w-3xl）；
 * - 只有用户消息是灰底气泡，助手回答是正文（可选中、可换行、无边框）；
 *   助手消息带一个小头像方块，和参考图一致 —— 一眼能分出「谁在说」；
 * - 输入框常驻底部、浮起一层，不随消息滚走；
 * - 元信息压成一行小灰字，不占版面；
 * - 空对话时是**居中的 hero**（应用头像 + 一句话 + 示例），不是一句
 *   「开始新的对话」—— 空态是第一印象，它该看起来像这个产品，而不是像
 *   「还没有数据」的后台表格。
 *
 * **W6.5 补 4：会话列表搬到侧栏了**。原来这一页左边有一个 `w-56` 的常驻列，
 * 现在它在 `AppSidebar` 里（`chat-session-list.tsx` 的 `ChatSessionNav`），
 * 当前是哪通对话由 `ChatWorkspaceProvider` 持有。这一页只负责渲染消息与输入。
 *
 * 输入框的样子（照参考图）：
 * - 一个**大圆角容器**（`rounded-[1.75rem]`），没聚焦时是淡淡填充、没有边框；
 * - 里面上半是 textarea，下半是工具行；
 * - 工具行左边是次要动作（⋯ 菜单），右边是模型选择 + 实心圆形发送键；
 * - 发送键是实心圆形，因为它是这一页唯一的主操作，该比别的东西都显眼。
 *
 * 两种发送方式都留着（交接文档 §8.1 要求）：圆形箭头 = 流式，⋯ 菜单里
 * 「非流式」= 一次性返回。这是唯一能当场对照「流式逐字到达 / 非流式一次给全」
 * 的地方，删掉任何一个这页就从对照实验退化成聊天框。两条路径都记用量。
 *
 * **W8-F2：顶部加「对话 / 任务」两档模式，左下角加工作目录选择器。**
 *
 * 原来输入框里有一个「工具」开关，语义是"这次要不要让模型调工具"。实际用下来
 * 它的问题是**和别的东西挤在一起**：同一行里既有它、又有模型选择器、又有发送键，
 * 而它一旦开着就每轮多花几倍 token，藏在输入框里容易被忘掉。改成顶部的两档
 * 模式，是因为它其实是**整通对话的形态**，不是一条消息的参数：
 *
 * - 对话：纯聊天，不带任何工具。想快速问一句、翻译、改写时用它。
 * - 任务：模型可以调工具（知识库检索、算术、工单、文件、MCP）。它会自己决定
 *   调不调，但**只有这一档才提供工具**。
 *
 * 档位放在页面顶部而不是输入框里，还有一个实际理由：切换它意味着"接下来这通
 * 对话的性质变了"，用户应该在心里明确地做这个动作，而不是在按发送前顺手一点。
 *
 * 流式路径的三个坑（都是踩过的）：
 * 1. `: ping` 心跳注释行必须跳过 —— `JSON.parse("ping")` 会抛；
 * 2. 请求号只在响应头 `X-Request-ID` 里，响应体全是 chunk；
 * 3. 中途停止要 `AbortController`，并保留已经收到的文本。
 */

import { useEffect, useRef, useState } from "react"
import {
  ArrowUpIcon,
  BoxIcon,
  CheckIcon,
  CopyIcon,
  EllipsisIcon,
  MessageSquareIcon,
  RotateCcwIcon,
  SquareIcon,
  WrenchIcon,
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
import { ApprovalCard } from "@/features/chat/approval-card"
import { useChatWorkspace } from "@/features/chat/chat-workspace-context"
import { ModelPicker } from "@/features/chat/model-picker"
import { ToolSteps } from "@/features/chat/tool-steps"
import { WorkspacePicker } from "@/features/chat/workspace-picker"
import type { ChatTurn, TurnMeta } from "@/features/chat/use-chat"
import { useAppState } from "@/lib/app-state"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { cn } from "cn"

export function ChatPage() {
  const { openSettings } = useAppState()
  const {
    state,
    turns,
    busy,
    sendingOnce,
    draft,
    setDraft,
    canSend,
    selectedModel,
    setSelectedModel,
    catalog,
    submitStream,
    submitOnce,
    retryStream,
    stop,
    rewindTo,
    activeTitle,
    agentEnabled,
    setAgentEnabled,
    pendingApprovals,
    answeringId,
    answerApproval,
  } = useChatWorkspace()

  // 档位就是原来那个"工具开关"的两种取值，只是现在它有名字了。
  const mode: "chat" | "task" = agentEnabled ? "task" : "chat"
  function setMode(next: "chat" | "task") {
    setAgentEnabled(next === "task")
  }

  const listRef = useRef<HTMLDivElement | null>(null)
  /** 用户是否贴着底部。往上翻看旧消息时，新字进来不该把他拽回底部。 */
  const stickToBottom = useRef(true)

  // 新内容到达时贴住底部 —— 但只在用户本来就贴着底部的时候。
  // 这里只写 DOM（scrollTop），不 setState，所以不受 set-state-in-effect 影响。
  useEffect(() => {
    const node = listRef.current
    if (node && stickToBottom.current) {
      node.scrollTop = node.scrollHeight
    }
  }, [turns])

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Cmd/Ctrl+Enter 发送：单独的 Enter 在 textarea 里应该换行。
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault()
      submitStream()
    }
  }

  function handleScroll() {
    const node = listRef.current
    if (!node) {
      return
    }
    // 离底部 40px 以内都算「贴着底部」。
    stickToBottom.current =
      node.scrollHeight - node.scrollTop - node.clientHeight < 40
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 页面标题：顶栏已经写着「对话」，所以这里放的是**当前话题名**，
          否则用户看不出自己在哪一通里。没有话题时不占位置。 */}
      {activeTitle ? (
        <div className="flex shrink-0 items-center gap-2 px-1 pb-2">
          <h1
            className="min-w-0 flex-1 truncate font-medium text-sm"
            title={activeTitle}
          >
            {activeTitle}
          </h1>
        </div>
      ) : (
        <h1 className="sr-only">对话</h1>
      )}

      {/* 对话区：唯一会滚动的地方，内容居中一列 */}
      <div
        ref={listRef}
        className="min-h-0 flex-1 overflow-y-auto"
        onScroll={handleScroll}
      >
        {turns.length === 0 ? (
          <EmptyState mode={mode} onPick={setDraft} />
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
                  // 沿用这条消息**原来的**方式重跑，而不是读当前开关：
                  // 用户改了开关再点重试时，用另一种方式重跑同一句提问会让
                  // 两次结果不可比 —— 而「可比」正是重试按钮的意义。
                  const wasAgent = turns[index]?.meta?.mode === "agent"
                  rewindTo(index - 1)
                  retryStream(previous.content, wasAgent)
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

          {/* 审批卡挂在输入框正上方（模式开关上面）：它是整页唯一**阻塞**
              的东西 —— 模型停在那里等答复，120 秒后自动变成拒绝。放进消息流
              会随滚动移出屏幕，用户只看到"对话卡住了"。详见 approval-card.tsx。 */}
          {pendingApprovals.map((item) => (
            <ApprovalCard
              key={item.approvalId}
              request={item}
              argumentsText={item.argumentsText}
              busy={answeringId === item.approvalId}
              onAnswer={(decision) => answerApproval(item.approvalId, decision)}
            />
          ))}

          {/* 模式开关放在输入框正上方、居中。
              这个位置是刻意的：空对话时它正好落在 hero 标题下方（和参考图的
              顺序一致），开始对话后它常驻输入框上方 —— 用户改主意时不用回头
              找，"我现在在哪个档、怎么换"始终在那一个位置。
              会话进行中就禁止切档：切了会让同一通对话里既有带工具的轮次、又有
              不带的，回看时完全看不出哪句是查过资料说的。 */}
          <div className="flex justify-center pb-2">
            <ModeSwitch mode={mode} onChange={setMode} disabled={busy} />
          </div>

          <form
            onSubmit={(event) => {
              event.preventDefault()
              submitStream()
            }}
          >
            {/* 大圆角容器：没聚焦时是淡填充、无边框；聚焦才描一圈环。
                参考图里这个盒子是「浮起的一块面」，不是带边框的输入框。 */}
            <div
              className={cn(
                "rounded-[1.75rem] bg-muted/50 px-4 pt-3 pb-2.5",
                "transition-colors focus-within:bg-muted/70 focus-within:ring-3 focus-within:ring-ring/20"
              )}
            >
              <Textarea
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                placeholder="提问，或直接说你想做什么"
                rows={1}
                disabled={busy}
                aria-label="提示词"
                onKeyDown={handleKeyDown}
                className={cn(
                  "max-h-40 min-h-11 resize-none border-0 bg-transparent px-0 py-1",
                  "text-base shadow-none placeholder:text-muted-foreground/70",
                  "focus-visible:border-transparent focus-visible:ring-0"
                )}
              />
              <div className="flex items-center gap-1 pt-1">
                {/* 工作目录只在任务档出现：对话档不调任何工具，摆一个选
                    文件的入口只会让人以为这次提问能读文件。
                    详见 workspace-picker.tsx。 */}
                {mode === "task" ? <WorkspacePicker /> : null}

                {/* 次要动作收进 ⋯：非流式是「对照实验」用的，不是每次都要点。
                    它留在这一页（交接文档 §8.1 要求），但不该和发送键抢位置。 */}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      className="rounded-full text-muted-foreground"
                      aria-label="更多发送方式"
                      title="更多发送方式"
                    >
                      <EllipsisIcon />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="start" className="w-52">
                    <DropdownMenuItem disabled={!canSend} onSelect={submitOnce}>
                      <ZapIcon />
                      非流式发送
                      {sendingOnce ? (
                        <Spinner className="ml-auto size-3" />
                      ) : null}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>

                {/* 模型选择贴在发送键左边（参考图的位置），用 ghost 观感，
                    让它看起来像输入框的一部分而不是一个表单控件。 */}
                <div className="ml-auto flex items-center gap-1">
                  <ModelPicker
                    catalog={catalog}
                    selected={selectedModel}
                    onSelect={setSelectedModel}
                    className="h-7 max-w-52 border-0 bg-transparent px-2 text-muted-foreground shadow-none hover:bg-accent"
                  />
                  {busy ? (
                    <Button
                      type="button"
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
                      <ArrowUpIcon />
                    </Button>
                  )}
                </div>
              </div>
            </div>
          </form>

          {/* 输入框下面一行极小的提示：字数是唯一「输入时想知道」的即时信息，
              放在盒子外面，不占盒子里的位置。 */}
          <div className="flex items-center justify-center pt-1.5 pb-1">
            <span className="text-muted-foreground/60 text-[11px] tabular-nums">
              {draft.trim().length > 0
                ? `${draft.trim().length} 字`
                : "Enter 换行 · ⌘/Ctrl + Enter 发送"}
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}

/**
 * 空对话的样子：居中的头像 + 一句话 + 提示。
 *
 * 为什么不是一行「开始新的对话」：空态是第一印象，它会决定用户觉得这是
 * 「一个还没加载出来的后台页面」还是「一个可以马上开始的产品」。输入框下方
 * 还有三段示例可点，比让他自己想第一句该问什么友好。
 *
 * `min-h-full grid place-items-center`：内容少时垂直居中，内容超高时（390px
 * 矮屏）仍然是正常的从顶部开始滚，不会被裁掉。
 */
function EmptyState({
  mode,
  onPick,
}: {
  mode: "chat" | "task"
  onPick: (text: string) => void
}) {
  // 示例只在"任务"档给：那一档要做的事是具体的（查知识库、读文件、算数），
  // 用户需要知道"它到底能干什么"；"对话"档就是聊天，给三条示例反而让这页
  // 看起来像一个通用聊天框 —— 而它本来不是。
  const examples =
    mode === "task"
      ? [
          "看看这个工作目录里有哪些 markdown 文件",
          "帮我算一下 2025 年成本涨 30% 后是多少",
          "查一下 TK-1002 这张工单现在什么情况",
        ]
      : []

  return (
    <div className="grid min-h-full place-items-center px-2 py-8">
      <div className="flex max-w-md flex-col items-center gap-3 text-center">
        <div className="flex size-14 items-center justify-center rounded-2xl bg-primary text-primary-foreground">
          <BoxIcon className="size-7" />
        </div>
        <p className="font-medium text-xl">你好，我是 LLM App Lab</p>
        <p className="text-muted-foreground text-sm">
          {mode === "task"
            ? "现在是任务模式：模型会自己决定要不要查知识库、算数、读文件。"
            : "现在是对话模式：纯聊天，模型不会调用任何工具。"}
        </p>
        {examples.length > 0 ? (
          <div className="flex flex-wrap items-center justify-center gap-1.5 pt-1">
            {examples.map((text) => (
              <Button
                key={text}
                type="button"
                variant="outline"
                size="sm"
                className="text-muted-foreground"
                onClick={() => {
                  onPick(text)
                }}
              >
                {text}
              </Button>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  )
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

  // 助手：不带头像、不带头部行 —— 一条消息直接就是正文。
  //
  // 试过照参考图加「模型名 + 几秒前」，去掉了：这里一条回复只有一个来源，
  // 头部那行信息在整页里重复出现，读起来像噪声；模型名与耗时本来就在底部
  // 元信息行里，时间对「刚发的一条」也没有判断价值。参考图是给多智能体
  // 场景设计的（每条消息可能来自不同 agent），这里没有那个问题。
  const awaitingFirstToken = turn.content.length === 0
  // 轨迹只来自 Agent 路径。`steps` 为空（或不在 agent 模式下）时组件本身
  // 返回 null，所以这里不必再判断 mode。
  const steps = turn.meta?.steps ?? []
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {/* 轨迹在正文**上方**：过程发生在答案之前，顺序上更自然；而收起时只有
          一行，不会把正文推下去。展开后才占版面 —— 那是用户的主动选择。 */}
      <ToolSteps steps={steps} stopReason={turn.meta?.stopReason} />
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

/**
 * 顶部那两档模式：对话 / 任务。
 *
 * 为什么是"两档"而不是"一个开关"：开关只能表达"开/关"，读者要在脑子里先记住
 * 关的时候是什么行为。两档各自有名字，用户在按下去之前就知道会发生什么。
 *
 * 为什么不用 `Tabs`：`Tabs` 的语义是"切内容面板"，这里切的是**同一页的行为**，
 * 面板没变。用 `role="group"` + `aria-pressed`，屏幕阅读器会念成"按下/未按下
 * 的按钮组"，这才是实际语义。
 *
 * 为什么"任务"档要看工作目录：任务档才提供文件工具，而没配工作目录时那三个
 * 工具压根不注册（见 `build_default_registry(file_root=...)`）。用户选了"任务"
 * 却发现模型读不了文件，是这个界面最容易产生的误解，所以这一档下面要直接
 * 写出当前能用的工具范围。
 */
function ModeSwitch({
  mode,
  onChange,
  disabled,
}: {
  mode: "chat" | "task"
  onChange: (next: "chat" | "task") => void
  disabled: boolean
}) {
  return (
    <div
      role="group"
      aria-label="对话模式"
      className="inline-flex items-center gap-0.5 rounded-full bg-muted/60 p-0.5"
    >
      <button
        type="button"
        aria-pressed={mode === "chat"}
        disabled={disabled}
        onClick={() => {
          onChange("chat")
        }}
        className={cn(
          "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs transition-colors",
          "disabled:pointer-events-none disabled:opacity-50",
          mode === "chat"
            ? "bg-background font-medium text-foreground shadow-sm"
            : "text-muted-foreground hover:text-foreground"
        )}
      >
        <MessageSquareIcon className="size-3.5" />
        对话
      </button>
      <button
        type="button"
        aria-pressed={mode === "task"}
        disabled={disabled}
        onClick={() => {
          onChange("task")
        }}
        className={cn(
          "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs transition-colors",
          "disabled:pointer-events-none disabled:opacity-50",
          mode === "task"
            ? "bg-background font-medium text-foreground shadow-sm"
            : "text-muted-foreground hover:text-foreground"
        )}
      >
        <WrenchIcon className="size-3.5" />
        任务
      </button>
    </div>
  )
}

/** 一行小灰字：方式 / 耗时 / 输出量 / 用量 / 模型。 */
function MetaLine({ meta }: { meta: TurnMeta }) {
  const parts: string[] = [
    meta.mode === "agent" ? "Agent" : meta.mode === "stream" ? "流式" : "非流式",
  ]
  // 被护栏截断的答案必须标出来。`ToolSteps` 的摘要行里也有一份，但那一行
  // 只在展开过折叠区时可见 —— 元信息行是常驻的，缺了它用户会把截断的答案
  // 当成完整答案。
  if (meta.stopReason === "max_steps") {
    parts.push("步数用尽")
  } else if (meta.stopReason === "token_budget") {
    parts.push("预算用尽")
  }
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
