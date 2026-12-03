/**
 * ① 对话页：内容居中一列（默认 840px，两侧可拖）、输入框常驻底部悬浮、空态是居中 hero；只负责渲染消息与输入。
 * 顶部「对话 / 任务」两档：只有任务档提供工具（知识库检索、算术、文件、MCP），对话档纯聊天。
 * 流式的三个坑：`: ping` 心跳行必须跳过（`JSON.parse("ping")` 会抛）、请求号只在响应头 `X-Request-ID`、中途停止要 `AbortController` 并保留已收文本。
 */

import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react"
import {
  ArrowUpIcon,
  BrainIcon,
  CheckIcon,
  CopyIcon,
  GlobeIcon,
  MessageSquareIcon,
  RotateCcwIcon,
  SquareIcon,
  WrenchIcon,
} from "lucide-react"

import {
  EmptyStateSuggestion,
  EmptyStateSuggestions,
} from "@/components/assistant-ui/elements/empty-state"
import {
  ghostButton,
  iconSwap,
  iconSwapIn,
  iconSwapOut,
  ShimmerLabel,
} from "@/components/assistant-ui/elements/surfaces"
import { StateError } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { ApprovalCard } from "@/features/chat/approval-card"
import { useChatWorkspace } from "@/features/chat/chat-workspace-context"
// 正文渲染器是首包最重的一块（react-markdown + remark-gfm + remark-breaks 及背后的 micromark），
// 空对话/第一屏/非对话页都不该等它 —— 所以拆成独立懒加载 chunk；`lazy` 只换加载时机，props 还是原来那份。
const MarkdownText = lazy(() =>
  import("@/features/chat/markdown-text").then((m) => ({ default: m.MarkdownText })),
)
import { ModelPicker } from "@/features/chat/model-picker"
import { ThinkingBlock } from "@/features/chat/thinking-block"
import { toggleThinking, useThinking } from "@/features/chat/use-thinking"
import { toggleWebSearch, useWebSearch } from "@/features/chat/use-web-search"
import { WebSearchBlock } from "@/features/chat/web-search-block"
import { TodoPanel } from "@/features/chat/todo-panel"
import { ToolSteps } from "@/features/chat/tool-steps"
import { WorkspacePicker } from "@/features/chat/workspace-picker"
import type {
  ChatColumn,
  ChatColumnSide,
} from "@/features/chat/use-chat-column-width"
import {
  CHAT_COLUMN_MAX,
  CHAT_COLUMN_MIN,
  useChatColumnWidth,
} from "@/features/chat/use-chat-column-width"
import type { ChatTurn, TurnMeta } from "@/features/chat/use-chat"
import { useAppState } from "@/lib/app-state"
import { fetchWebStatus } from "@/lib/api"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { cn } from "cn"

export function ChatPage() {
  const { openSettings } = useAppState()
  // 「思考」开关：输入区那颗按钮与每条回答的折叠块读同一份值。
  const thinkingOn = useThinking()
  // 「先搜网页」开关：只在对话档出现；后端没配 SearXNG 时置灰。
  const webSearchOn = useWebSearch()
  const webSearchReady = useWebSearchConfigured()
  const {
    state,
    turns,
    todos,
    busy,
    draft,
    setDraft,
    canSend,
    selectedModel,
    setSelectedModel,
    catalog,
    submitStream,
    retryStream,
    stop,
    rewindTo,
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

  // 列宽：默认 840px，两侧可拖。rootRef 量的是「这一刻最多能显示多宽」—— 窗口窄就跟着窄，但存下来的意图不变。
  const {
    measure: measureColumn,
    width: columnWidth,
    canResize: canResizeColumn,
    draggingSide: draggingColumnSide,
    onPointerDown: onColumnPointerDown,
    onPointerMove: onColumnPointerMove,
    onPointerUp: onColumnPointerUp,
    onPointerCancel: onColumnPointerCancel,
    grow: growColumn,
    reset: resetColumn,
  } = useChatColumnWidth()
  // 两侧拖拽带贴着列的左右边界往外让；容器比列窄时（首帧还没量到）退化成贴边，不会跑到负坐标去。
  const columnInset = `max(0px, calc((100% - ${columnWidth}px) / 2 - 12px))`

  const listRef = useRef<HTMLDivElement | null>(null)
  /** 用户是否贴着底部。往上翻看旧消息时，新字进来不该把他拽回底部。 */
  const stickToBottom = useRef(true)
  // 悬浮输入区的实际高度：待办条展开、错误条出现都会改变它，写死 padding 必然对不上。
  const composerObserver = useRef<ResizeObserver | null>(null)
  const [composerHeight, setComposerHeight] = useState(0)
  const measureComposer = useCallback((node: HTMLDivElement | null) => {
    composerObserver.current?.disconnect()
    composerObserver.current = null
    if (node === null) {
      return
    }
    const observer = new ResizeObserver(() => setComposerHeight(node.offsetHeight))
    observer.observe(node)
    composerObserver.current = observer
    setComposerHeight(node.offsetHeight)
  }, [])

  // 新内容到达时贴住底部 —— 但只在用户本来就贴着底部时。这里只写 DOM（scrollTop）不 setState，所以不受 set-state-in-effect 影响。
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

  // 有内容之后输入框才离开流内、改成贴底悬浮：这一个布尔值决定两处结构 —— 消息区要不要补 pb-40、输入框是不是 absolute。
  const hasTurns = turns.length > 0

  /**
   * 输入区整块（错误条 + 审批卡 + 档位开关 + 输入框 + 字数提示）。抽成变量是因为它要在**两个位置**出现：
   * 空态时在居中 hero 里（问候语下面 `mt-7`），有内容时在底部的 absolute 悬浮层里 —— 共用一份结构，免得改一处忘一处。
   */
  const composer = (
    <div className="flex flex-col">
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

      {/* 空态：一个 provider 都没配时，POST 会回 409 `no_model_configured`。
          与其让用户发出去再吃一个红条，不如在输入框上方常驻一条路标 ——
          这是"第一次启动"的必经之地，不是错误状态。 */}
      {catalog.phase === "ready" && catalog.models.length === 0 ? (
        <div className="flex items-center justify-center gap-2 pb-2 text-[12.5px] text-muted-foreground">
          <span>还没有可用的模型：先在设置里添加一个模型提供商</span>
          <button
            type="button"
            onClick={() => openSettings("providers")}
            className="rounded-full px-2 py-0.5 text-foreground underline decoration-border underline-offset-4 transition-colors duration-200 hover:bg-foreground/[0.06] motion-reduce:transition-none"
          >
            去设置
          </button>
        </div>
      ) : null}

      <form
        onSubmit={(event) => {
          event.preventDefault()
          submitStream()
        }}
      >
        {/* 输入框：圆角矩形（不是药丸）+ 两行结构。
            表面照 demo 的 `.composer-box`：`rounded-2xl` + 一层淡描边 +
            极淡的投影；聚焦只把描边提到 `border-foreground/20`，不加 ring ——
            输入区是常驻的，一圈环会让整页底部一直在闪。
            不再用 `bg-muted/50`：`--muted` 在这套设计里只给文字颜色。 */}
        <div
          className={cn(
            "rounded-2xl border border-border/60 bg-background shadow-sm shadow-black/[0.02]",
            "transition-colors duration-200 focus-within:border-foreground/20",
            "dark:bg-popover dark:shadow-black/20 motion-reduce:transition-none"
          )}
        >
          {/* 待办条放在输入框内部顶端：折叠起来只占一行，展开也只是把输入框撑高，
              不会再浮在消息文字上面。 */}
          <TodoPanel todos={todos} />
          <Textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="发消息，@ 指定文件，/ 调命令"
            rows={1}
            disabled={busy}
            aria-label="提示词"
            onKeyDown={handleKeyDown}
            className={cn(
              // 把 Textarea 自带的 field 表面整个盖掉：输入框已经在圆角矩形里，里面不该再有自己的一层底色和圆角。
              // `dark:bg-transparent` 不能省 —— 基件里写的是 `dark:bg-foreground/[0.06]`（深色下的近白色 6% 底），
              // 只盖 `bg-transparent` 挡不住它（`dark:` 变体在同一属性上优先级更高），深色里会浮出一层浅色块。
              "max-h-56 min-h-[96px] resize-none rounded-none border-0 bg-transparent px-4 pt-3.5 pb-0",
              "text-[13.5px] leading-relaxed caret-blue-500 shadow-none dark:caret-blue-400",
              "placeholder:text-muted-foreground/60",
              "hover:bg-transparent focus-visible:bg-transparent focus-visible:ring-0",
              "dark:bg-transparent dark:hover:bg-transparent dark:focus-visible:bg-transparent"
            )}
          />
          {/* 工具行：永远在占位行下面单独一行。左边是「这次对话能碰什么」，
              右边是「用哪个模型发」，中间 `ml-auto` 把它们分开。 */}
          <div className="flex items-center gap-1.5 overflow-hidden px-2 pt-2 pb-2">
            <div className="flex min-w-0 items-center gap-1">
              {/* 工作目录只在任务档出现：对话档不调任何工具，摆一个选
                  文件的入口只会让人以为这次提问能读文件。
                  详见 workspace-picker.tsx。 */}
              {mode === "task" ? <WorkspacePicker /> : null}

              {/* 「先搜网页」开关：和思考一样只在对话档出现（任务档有自己的 web_search 工具）。
                  位置挨着思考开关 —— 两个都是"这一问怎么跑"的即时选择。 */}
              {mode === "chat" ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className={cn(
                    "text-muted-foreground",
                    webSearchOn && webSearchReady && "bg-foreground/[0.08] text-foreground",
                    !webSearchReady && "opacity-40"
                  )}
                  aria-pressed={webSearchOn}
                  aria-label="网页搜索"
                  disabled={!webSearchReady}
                  title={
                    webSearchReady
                      ? webSearchOn
                        ? "关闭网页搜索（当前会先搜网页再回答）"
                        : "打开网页搜索"
                      : "后端还没配置网页搜索：设置 WEB_SEARCH_BASE_URL"
                  }
                  onClick={toggleWebSearch}
                >
                  <GlobeIcon className="size-4" />
                </Button>
              ) : null}

              {/* 「思考」开关：**只在对话模式出现**。
                  任务模式的每一步都要先想「下一步做什么」，关掉思考等于让它盲选
                  工具 —— 所以那边一律思考，没有可切换的东西就不给按钮。
                  它和工作目录挨着 —— 都是"这次对话怎么跑"的即时选择。 */}
              {mode === "chat" ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className={cn(
                    "text-muted-foreground",
                    thinkingOn && "bg-foreground/[0.08] text-foreground"
                  )}
                  aria-pressed={thinkingOn}
                  aria-label="思考"
                  title={thinkingOn ? "关闭思考（更快、更省 token）" : "打开思考"}
                  onClick={toggleThinking}
                >
                  <BrainIcon className="size-4" />
                </Button>
              ) : null}
            </div>

            {/* 模型选择贴在发送键左边（参考图的位置），用 `chip` 档：
                无填充底、`h-7`、12px、前置状态点 —— 看起来是输入框的
                一部分，而不是嵌进去的一个表单控件。见 model-picker.tsx。 */}
            <div className="ml-auto flex shrink-0 items-center gap-1">
              <ModelPicker
                catalog={catalog}
                selected={selectedModel}
                onSelect={setSelectedModel}
                chip
                className="max-w-56"
              />
              {/* 发送 / 停止是同一颗键：图标交叉淡入淡出，不换节点。
                  行为照旧 —— 忙时 `type="button"`（点它只停、不提交），
                  闲时 `type="submit"`（提交表单）。
                  底色是淡前景底（不是墨色）：这一页的蓝色只属于「正在流式」。 */}
              <Button
                type={busy ? "button" : "submit"}
                size="icon-sm"
                disabled={!busy && !canSend}
                onClick={busy ? stop : undefined}
                aria-label={busy ? "停止" : "发送"}
                title={busy ? "停止" : "发送"}
                className="grid size-7 shrink-0 place-items-center rounded-full bg-foreground/[0.10] text-foreground hover:bg-foreground/[0.16]"
              >
                <span className="grid place-items-center">
                  <ArrowUpIcon
                    className={cn(iconSwap, "size-4", busy ? iconSwapOut : iconSwapIn)}
                  />
                  <SquareIcon
                    className={cn(
                      iconSwap,
                      "size-3 fill-current",
                      busy ? iconSwapIn : iconSwapOut
                    )}
                  />
                </span>
              </Button>
            </div>
          </div>
        </div>
      </form>

      {/* 输入框下面一行极小的提示：字数是唯一「输入时想知道」的即时信息，
          放在输入框外面，不占它里面的位置。 */}
      <div className="flex items-center justify-center pt-1.5 pb-1">
        <span className="text-muted-foreground/60 text-[11px] tabular-nums">
          {draft.trim().length > 0
            ? `${draft.trim().length} 字`
            : "Enter 换行 · ⌘/Ctrl + Enter 发送"}
        </span>
      </div>
    </div>
  )

  return (
    // relative：有内容时输入框和渐变遮罩都是 absolute，锚在这一层上。
    <div
      ref={measureColumn}
      className="relative flex min-h-0 flex-1 flex-col"
    >
      {/* 顶栏已经写着「对话」，话题名在侧栏那一条上高亮着，这里不再重复
          一遍 —— 一条永远跟侧栏重复的标题只是把内容往下推 30px。
          页面级的可访问名还得有，所以留一个 sr-only 的 h1。 */}
      <h1 className="sr-only">对话</h1>

      {hasTurns ? (
        <>
          {/* 对话区：唯一会滚动的地方。居中一列 + 底部留出悬浮输入框的高度。 */}
          <div
            ref={listRef}
            className="min-h-0 flex-1 overflow-y-auto"
            onScroll={handleScroll}
          >
            <div
              className="mx-auto flex max-w-full flex-col gap-6 px-6 pt-6"
              style={{ width: columnWidth, paddingBottom: composerHeight + 40 }}
            >
              {turns.map((turn, index) => (
                <TurnRow
                  key={turn.id}
                  turn={turn}
                  isLast={index === turns.length - 1}
                  onRetry={() => {
                    // 重试 = 撤回这一轮再重发：先截断到那条提问之前，否则同一句会在列表里出现两次、失败留下的空回复也会卡在中间。
                    const previous = turns[index - 1]
                    if (!previous || previous.role !== "user") {
                      return
                    }
                    // 沿用这条消息**原来的**方式重跑，而不是读当前开关：用另一种方式重跑同一句提问会让两次结果不可比 ——
                    // 而「可比」正是重试按钮的意义。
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
          </div>

          {/* 渐变遮罩：让消息在输入框上方**淡出**而不是被硬切一刀。
              `pointer-events-none` 是必须的 —— 否则它会把这一条上的滚动/选中
              全吃掉（它盖在滚动区上）。高度跟着输入区走（待办展开、错误条都会把它撑高）。 */}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-48 bg-gradient-to-t from-background via-background/90 to-transparent" />

          {/* 贴底悬浮层：只有"有内容"时才这样。空态输入框跟着问候语走。 */}
          <div
            ref={measureComposer}
            className="composer-dock absolute inset-x-0 bottom-0"
          >
            <div
              className="mx-auto max-w-full px-6 pt-4 pb-4"
              style={{ width: columnWidth }}
            >
              {composer}
            </div>
          </div>
        </>
      ) : (
        // 空态：整块（问候语 + 输入框）垂直居中；`pb-16` 让视觉重心略高于几何中心（完全居中看起来会偏低）。
        // `overflow-y-auto` 兜住矮屏（390px）：Grid 的 `place-items-center` 内容超高时正常从顶部滚，不像 Flex 的 center 会裁掉上端。
        <div className="grid min-h-0 flex-1 place-items-center overflow-y-auto px-6 pb-16">
          <div className="max-w-full" style={{ width: columnWidth }}>
            <h2 className="text-center text-[28px] leading-tight font-medium tracking-tight">
              你好，我是 MustBknown
            </h2>
            {mode === "task" ? (
              <p className="text-muted-foreground mt-2.5 text-center text-[13px] leading-relaxed">
                能查知识库、读写文件、跑代码
              </p>
            ) : null}
            {/* mt-7：输入框贴着问候语，不是钉在底边。 */}
            <div className="mt-7">{composer}</div>
            <EmptyHeroSuggestions mode={mode} onPick={setDraft} />
          </div>
        </div>
      )}

      {canResizeColumn ? (
        <>
          <ColumnHandle
            side="left"
            inset={columnInset}
            width={columnWidth}
            dragging={draggingColumnSide === "left"}
            onPointerDown={onColumnPointerDown}
            onPointerMove={onColumnPointerMove}
            onPointerUp={onColumnPointerUp}
            onPointerCancel={onColumnPointerCancel}
            onGrow={growColumn}
            onReset={resetColumn}
          />
          <ColumnHandle
            side="right"
            inset={columnInset}
            width={columnWidth}
            dragging={draggingColumnSide === "right"}
            onPointerDown={onColumnPointerDown}
            onPointerMove={onColumnPointerMove}
            onPointerUp={onColumnPointerUp}
            onPointerCancel={onColumnPointerCancel}
            onGrow={growColumn}
            onReset={resetColumn}
          />
        </>
      ) : null}
    </div>
  )
}

/**
 * 列的一侧拖拽带：常态下必须看起来像没有边界，所以是一条悬停才出现的细条；命中区比细条宽得多（16px），否则抓不住。
 * 键盘也能调：拿到焦点后左右方向键一档 32px；双击回到默认宽度。
 */
function ColumnHandle({
  side,
  inset,
  width,
  dragging,
  onPointerDown,
  onPointerMove,
  onPointerUp,
  onPointerCancel,
  onGrow,
  onReset,
}: {
  side: ChatColumnSide
  inset: string
  width: number
  dragging: boolean
  onPointerDown: ChatColumn["onPointerDown"]
  onPointerMove: ChatColumn["onPointerMove"]
  onPointerUp: ChatColumn["onPointerUp"]
  onPointerCancel: ChatColumn["onPointerCancel"]
  onGrow: ChatColumn["grow"]
  onReset: ChatColumn["reset"]
}) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="调整对话栏宽度"
      aria-valuemin={CHAT_COLUMN_MIN}
      aria-valuemax={CHAT_COLUMN_MAX}
      aria-valuenow={width}
      tabIndex={0}
      style={side === "left" ? { left: inset } : { right: inset }}
      className="group absolute top-0 bottom-0 z-10 flex w-4 cursor-col-resize touch-none items-stretch justify-center outline-hidden focus-visible:ring-1 focus-visible:ring-foreground/20"
      onPointerDown={(event) => onPointerDown(side, event)}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onDoubleClick={onReset}
      onKeyDown={(event) => {
        if (event.key === "ArrowRight") {
          event.preventDefault()
          onGrow(1)
        } else if (event.key === "ArrowLeft") {
          event.preventDefault()
          onGrow(-1)
        }
      }}
    >
      <span
        aria-hidden
        className={cn(
          "my-6 w-[3px] rounded-full bg-foreground/25 transition-opacity duration-200 group-hover:opacity-100 motion-reduce:transition-none",
          dragging ? "opacity-100" : "opacity-0"
        )}
      />
    </div>
  )
}

/**
 * 空态下方的示例（只在「任务」档给）：对话档就是聊天，给三条示例反而让这页看起来像通用聊天框。
 * 位置从「问候语和输入框之间」挪到**输入框下面** —— 输入框要贴着问候语（`mt-7`），夹在中间会把 28px 撑成一大块。
 */
function EmptyHeroSuggestions({
  mode,
  onPick,
}: {
  mode: "chat" | "task"
  onPick: (text: string) => void
}) {
  const examples =
    mode === "task"
      ? [
          "看看这个工作目录里有哪些 markdown 文件",
          "写一个 python 脚本统计目录下每个文件的字节数，跑通了再告诉我结果",
          "帮我算一下 2025 年成本涨 30% 后是多少",
        ]
      : []

  if (examples.length === 0) {
    return null
  }

  return (
    <EmptyStateSuggestions className="mt-5">
      {examples.map((text, index) => (
        <EmptyStateSuggestion
          key={text}
          index={index}
          onClick={() => {
            onPick(text)
          }}
        >
          {text}
        </EmptyStateSuggestion>
      ))}
    </EmptyStateSuggestions>
  )
}

/** 后端有没有配 SearXNG。没配时搜索开关置灰 —— 配完数据目录里的 `.env` 重启即可。 */
function useWebSearchConfigured(): boolean {
  const [configured, setConfigured] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    fetchWebStatus(controller.signal)
      .then((status) => {
        setConfigured(status.configured)
      })
      .catch(() => {
        // 拿不到状态按未配置处理：宁可置灰，也不要在点击后才报 409。
        setConfigured(false)
      })
    return () => {
      controller.abort()
    }
  }, [])
  return configured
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
  // Hook 必须在任何早退之前调用：用户消息那条分支会 `return`，把 useThinking() 放在后面就成了条件调用 Hook。
  const showThinking = useThinking()

  if (turn.role === "user") {
    // 用户消息：右对齐淡底气泡，宽度上限 85% —— 再宽就和助手正文一样长，读起来分不清「我说的」和「它说的」。
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] min-w-0 rounded-2xl bg-foreground/[0.06] px-3.5 py-2 dark:bg-foreground/[0.08]">
          <Suspense fallback={<p className="whitespace-pre-wrap">{turn.content}</p>}>
            <MarkdownText content={turn.content} variant="user" />
          </Suspense>
        </div>
      </div>
    )
  }

  // 助手：不套气泡、不带头部行 —— 一条回复只有一个来源，模型名与耗时本来就在底部元信息行里，
  // 照参考图加「模型名 + 几秒前」只会让整页重复出现同一信息（参考图是给多智能体场景设计的）。
  const awaitingFirstToken = turn.content.length === 0
  // 推理模型先吐几十片思考、正文要等 0.8–2.0 秒才出现：这段时间把思考内容显示出来 —— 内容本身不重要，
  // 重要的是「它在动」，否则屏幕上只有一句"正在输入"，看起来就像卡住了。
  const thinking = turn.reasoning?.trim() ?? ""
  // 有可见的思考块时不再显示「正在输入」占位：联网轮的思考排在正文之前，光靠 `thinking` 判断会误报。
  const hasVisibleThinking =
    turn.parts !== undefined
      ? turn.parts.some((part) => part.kind === "thinking" && part.text.trim().length > 0)
      : showThinking && thinking.length > 0
  // 轨迹只来自 Agent 路径；`steps` 为空时组件本身返回 null，所以这里不必再判断 mode。
  const steps = turn.meta?.steps ?? []
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {/* 轨迹在正文**上方**：过程发生在答案之前，顺序上更自然；而收起时只有
          一行，不会把正文推下去。展开后才占版面 —— 那是用户的主动选择。 */}
      <ToolSteps steps={steps} stopReason={turn.meta?.stopReason} />
      {/* 联网轮按发生顺序排：思考 → 搜索 → 再思考。正文永远在最后。 */}
      {turn.parts !== undefined
        ? turn.parts.map((part, index) =>
            part.kind === "search" ? (
              <WebSearchBlock key={`search-${index}`} report={part.report} busy={false} />
            ) : showThinking && part.text.trim().length > 0 ? (
              <ThinkingBlock
                key={`think-${index}`}
                text={part.text.trim()}
                streaming={
                  isLast && awaitingFirstToken && index === (turn.parts?.length ?? 0) - 1
                }
              />
            ) : null
          )
        : showThinking && thinking.length > 0 && (
            <ThinkingBlock text={thinking} streaming={isLast && awaitingFirstToken} />
          )}
      {awaitingFirstToken ? (
        hasVisibleThinking ? null : (
          // 等第一个字：不打裸 Spinner，改成一串会走动的光（`shimmer`）—— 转圈在这里是错的信息，请求已经回来了，正在长的是文字。
          <p className="text-muted-foreground flex items-center gap-2 text-[13.5px]">
            <ShimmerLabel active className="relative inline-block leading-none">
              正在输入
            </ShimmerLabel>
          </p>
        )
      ) : (
        // 助手正文**不套气泡**：直排、可选中、可换行。行高 1.8 等排版参数搬进了 `MarkdownText`，
        // 因为它要同时管住段间距和代码块的内边距。
        <Suspense fallback={<p className="whitespace-pre-wrap">{turn.content}</p>}>
          <MarkdownText content={turn.content} />
        </Suspense>
      )}

      {/* 操作行：和参考产品一样，图标一行、元信息下一行。
          按钮用 `ghostButton size-7` 的圆形淡底 —— 照 vendor `MessageActions`
          的观感（它自己的 props 是写死的四个动作，这里只要复制 + 重试两个，
          套它的 props 会改行为）。
          耗时放在这一行右边（`font-mono tabular-nums`）：它是"这一条回答花了
          多久"，和复制/重试一样是**对这一条**的操作反馈；其余元信息（用量、
          模型、是否被截断）仍走下面那行 MetaLine。 */}
      <div className="mt-2.5 flex items-center gap-0.5">
        <CopyAction text={turn.content} />
        {isLast && !awaitingFirstToken && previousUser ? (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="重试"
            title="重试"
            onClick={onRetry}
            className={ghostButton}
          >
            <RotateCcwIcon className="size-3.5" />
          </Button>
        ) : null}
        {turn.meta ? (
          <span className="text-muted-foreground/70 ml-1 font-mono text-[11px] tabular-nums">
            {formatMs(turn.meta.latencyMs)}
          </span>
        ) : null}
      </div>
      {turn.meta ? <MetaLine meta={turn.meta} /> : null}
    </div>
  )
}

/**
 * 复制按钮：点完变成对勾，1.5 秒复原。`variant="ghost"` 是必须的 —— `<Button>` 默认变体是 `bg-primary` 深色实心，
 * 它会把 `ghostButton` 只写 hover、不写静止态背景的配方盖掉，变成两个 28px 黑色实心圆。
 */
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
      size="icon-sm"
      aria-label="复制"
      title="复制"
      disabled={text.length === 0}
      onClick={() => void handleCopy()}
      className={ghostButton}
    >
      {copied ? (
        <CheckIcon className="size-3.5" />
      ) : (
        <CopyIcon className="size-3.5" />
      )}
    </Button>
  )
}

/**
 * 顶部那两档模式：对话 / 任务。两档各有名字，用户在按下去之前就知道会发生什么（开关只表达开/关）。
 * 不用 `Tabs`（那切的是内容面板，这里切的是同一页的行为）：用 `role="group"` + `aria-pressed`，读屏会念成按下/未按下的按钮组。
 * 「任务」档才提供文件工具，没配工作目录时那三个工具压根不注册（见 `build_default_registry(file_root=...)`），所以要写出可用范围。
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
  const optionClass = (active: boolean) =>
    cn(
      "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] transition-colors duration-150 motion-reduce:transition-none",
      "disabled:pointer-events-none disabled:opacity-50",
      // 选中 = 再深一档的前景底（外壳已是 `bg-foreground/[0.03]`，选中用 `/[0.06]` 压上去就够了），
      // 靠 `text-foreground` vs `text-muted-foreground` 分清前后，不换底色也不加阴影。
      active
        ? "bg-foreground/[0.06] font-medium text-foreground dark:bg-foreground/[0.09]"
        : "text-muted-foreground hover:text-foreground"
    )

  return (
    <div
      role="group"
      aria-label="对话模式"
      className="inline-flex items-center gap-0.5 rounded-full bg-foreground/[0.03] p-[3px] dark:bg-foreground/[0.05]"
    >
      <button
        type="button"
        aria-pressed={mode === "chat"}
        disabled={disabled}
        onClick={() => {
          onChange("chat")
        }}
        className={optionClass(mode === "chat")}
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
        className={optionClass(mode === "task")}
      >
        <WrenchIcon className="size-3.5" />
        任务
      </button>
    </div>
  )
}

/**
 * 一行小灰字：方式 / 输出量 / 用量 / 模型。耗时移到操作行去显示了（见 `TurnRow`），这里不再重复。
 */
function MetaLine({ meta }: { meta: TurnMeta }) {
  const parts: string[] = [
    meta.mode === "agent" ? "Agent" : meta.mode === "stream" ? "流式" : "非流式",
  ]
  // 被护栏截断的答案必须标出来：`ToolSteps` 的摘要行里也有一份，但那一行只在展开过折叠区时可见 ——
  // 元信息行是常驻的，缺了它用户会把截断的答案当成完整答案。
  if (meta.stopReason === "max_steps") {
    parts.push("步数用尽")
  } else if (meta.stopReason === "token_budget") {
    parts.push("预算用尽")
  }
  if (meta.incomplete) {
    // 半句话照常留在界面上（用户看得见断在哪），但要说明它没说完，而且它不会进下一轮的上下文 —— 见 use-chat.ts 的 buildHistory()。
    parts.push("已中断")
  }
  // 压缩过就必须说一声：用户看不到「压缩」，只看得到模型忽然记得/不记得某段，没有这个角标任何一次「它怎么忘了」都只能靠猜。
  // 放元信息行而不是 `ToolSteps` 里，是因为没有工具调用的轮次（纯流式 / 非流式）根本不渲染那条折叠区，而压缩三种模式都会发生。
  if (meta.compactions !== undefined && meta.compactions > 0) {
    parts.push(`已压缩 ${formatInt(meta.compactions)} 次`)
  }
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
    <p className="text-muted-foreground/70 text-[11px] tabular-nums">
      {parts.join(" · ")}
    </p>
  )
}
