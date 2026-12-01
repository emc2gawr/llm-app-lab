/**
 * ① 对话页 —— 开放布局的聊天界面。
 *
 * 布局按「对话产品」的样子来（参考 LobeChat），不是运维控制台：
 * - 整页没有边框大盒子，对话区就是页面本身，内容居中一列（默认 576px，
 *   两侧可拖，见 `use-chat-column-width.ts`）；
 * - 只有用户消息是淡底气泡，助手回答是正文（可选中、可换行、无边框）；
 * - 输入框常驻底部、浮起一层，不随消息滚走；
 * - 元信息压成一行小灰字，不占版面；
 * - 空对话时是**居中的 hero**（一句话 + 一行说明 + 示例），不是一句
 *   「开始新的对话」—— 空态是第一印象，它该看起来像这个产品，而不是像
 *   「还没有数据」的后台表格。
 *
 * **W6.5 补 4：会话列表搬到侧栏了**。原来这一页左边有一个 `w-56` 的常驻列，
 * 现在它在 `AppSidebar` 里（`chat-session-list.tsx` 的 `ChatSessionNav`），
 * 当前是哪通对话由 `ChatWorkspaceProvider` 持有。这一页只负责渲染消息与输入。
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
 * ## 外观（2026-11 布局落版）
 *
 * 视觉真源是 demo 的 `chat-empty` / `chat-thread` 两屏，这一版把「药丸输入框 +
 * 通栏底部」换成了**圆角矩形输入框 + 居中一列 + 有内容时悬浮贴底**：
 *
 * 1. 输入框从药丸（`rounded-[26px]`）改成圆角矩形（`rounded-2xl`），并且
 *    **两行结构**：占位行独占一行（`px-4 pt-3.5`），工具行在下面
 *    （`flex items-center gap-1.5 overflow-hidden px-2 pt-2 pb-2`）。
 *    一行放不下"打字的地方 + 模型 + 发送"，挤在一行会让输入区永远只有一行高。
 * 2. 发送键不再是墨色实心：`bg-foreground/[0.10]` + hover `/[0.16]`。
 *    这一页唯一的强调色留给"正在流式"的蓝色，一颗黑色发送键会跟它抢。
 *    箭头与方块两个图标都常驻，靠 `iconSwap` 交叉淡入，不条件渲染（切换时会闪）。
 * 3. 内容居中一列，宽度**可拖**：默认 576px（约 60 个汉字，超过这个数眼睛
 *    就要来回找行首），两侧各有一条 16px 的透明拖拽带，可在 480–1440px 之间
 *    拖，选择记在 localStorage 里。见 `use-chat-column-width.ts`。
 * 4. **输入框有两种位置**，不是一种：空态时它贴着问候语（`mt-7`，和问候语一起
 *    垂直居中），**有内容时才**改成 `absolute` 贴底 + 一层渐变遮罩。空态就把
 *    输入框钉在底边，会让页面中上部空出半屏，看起来像加载失败。
 * 5. 消息区补 `pb-40`：贴底输入框是 absolute 的，不占流内高度，不补这层
 *    最后一条消息会被压在输入框下面。
 * 6. 用户消息右对齐气泡；助手回答**不套气泡**，正文直排
 *    `text-[13.5px] leading-[1.8] text-foreground/90`。
 *
 * 流式路径的三个坑（都是踩过的）：
 * 1. `: ping` 心跳注释行必须跳过 —— `JSON.parse("ping")` 会抛；
 * 2. 请求号只在响应头 `X-Request-ID` 里，响应体全是 chunk；
 * 3. 中途停止要 `AbortController`，并保留已经收到的文本。
 */

import { lazy, Suspense, useEffect, useRef, useState } from "react"
import {
  ArrowUpIcon,
  BrainIcon,
  CheckIcon,
  CopyIcon,
  EllipsisIcon,
  MessageSquareIcon,
  RotateCcwIcon,
  SquareIcon,
  WrenchIcon,
  ZapIcon,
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
// 正文渲染器是首包最重的一块：react-markdown + remark-gfm + remark-breaks
// （还有它们背后的 micromark 全家桶）只为了「消息里有字要显示」才需要。
// 空对话、第一屏、以及所有非对话页都不该等它 —— 所以拆成独立的懒加载 chunk。
// 类型不受影响：`lazy` 只是换了个加载时机，props 还是原来那份。
const MarkdownText = lazy(() =>
  import("@/features/chat/markdown-text").then((m) => ({ default: m.MarkdownText })),
)
import { ModelPicker } from "@/features/chat/model-picker"
import { ThinkingBlock } from "@/features/chat/thinking-block"
import { toggleThinking, useThinking } from "@/features/chat/use-thinking"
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
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { cn } from "cn"

export function ChatPage() {
  const { openSettings } = useAppState()
  // 「思考」开关：输入区那颗按钮与每条回答的折叠块读同一份值。
  const thinkingOn = useThinking()
  const {
    state,
    turns,
    todos,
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

  // 列宽：默认 576px，两侧可拖。rootRef 挂到最外层那块上，用它的宽度
  // 决定「这一刻最多能显示多宽」——窗口窄就跟着窄，但存下来的意图不变。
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
  // 两侧拖拽带的位置：贴着列的左右边界往外让。容器比列窄时（首帧还没
  // 量到）退化成贴边，不会跑到负坐标去。
  const columnInset = `max(0px, calc((100% - ${columnWidth}px) / 2 - 12px))`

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

  // 有内容之后输入框才离开流内、改成贴底悬浮。这一个布尔值决定两处结构：
  // 消息区要不要补 pb-40、输入框是不是 absolute。
  const hasTurns = turns.length > 0

  /**
   * 输入区整块（错误条 + 审批卡 + 档位开关 + 输入框 + 字数提示）。
   *
   * 抽成一个变量是因为它要出现在**两个位置**：空态时在居中 hero 里（问候语
   * 下面 `mt-7`），有内容时在底部的 absolute 悬浮层里。两处共用同一份结构，
   * 免得样式改一处忘一处。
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

      {/* 待办面板和审批卡挤在同一个位置：两者都是"模型需要你知道的事"，
          而且都只在真有事的时候才出现。待办在审批卡下面 —— 审批是**阻塞**
          的（模型停在那里等人），待办只是进度，前者优先级更高。 */}
      <TodoPanel todos={todos} />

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
          <Textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="发消息，@ 指定文件，/ 调命令"
            rows={1}
            disabled={busy}
            aria-label="提示词"
            onKeyDown={handleKeyDown}
            className={cn(
              // 把 Textarea 自带的 field 表面整个盖掉：输入框已经在圆角矩形里，
              // 里面不该再有自己的一层底色和圆角，否则是"盒子里套盒子"。
              //
              // `dark:bg-transparent` 不能省 —— 基件里写的是
              // `dark:bg-foreground/[0.06]`，那是深色下的**近白色** 6% 底，
              // 只盖 `bg-transparent` 挡不住它（`dark:` 变体优先级在同一个
              // 属性上更高），结果深色模式里圆角矩形内又浮出一层浅色块。
              "max-h-40 min-h-0 resize-none rounded-none border-0 bg-transparent px-4 pt-3.5 pb-0",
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

              {/* 次要动作收进 ⋯：非流式是「对照实验」用的，不是每次都要点。
                  它留在这一页（交接文档 §8.1 要求），但不该和发送键抢位置。 */}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground"
                    aria-label="更多发送方式"
                    title="更多发送方式"
                  >
                    <EllipsisIcon className="size-4" />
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

              {/* 「思考」开关：**只在对话模式出现**。
                  任务模式的每一步都要先想「下一步做什么」，关掉思考等于让它盲选
                  工具 —— 所以那边一律思考，没有可切换的东西就不给按钮。
                  放在⋯旁边而不是设置里 —— 它是"这次对话怎么看"的即时选择。 */}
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
              className="mx-auto flex max-w-full flex-col gap-6 px-6 pt-6 pb-40"
              style={{ width: columnWidth }}
            >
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
          </div>

          {/* 渐变遮罩：让消息在输入框上方**淡出**而不是被硬切一刀。
              `pointer-events-none` 是必须的 —— 否则它会把这一条上的滚动/选中
              全吃掉（它盖在滚动区上）。 */}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-32 bg-gradient-to-t from-background via-background/90 to-transparent" />

          {/* 贴底悬浮层：只有"有内容"时才这样。空态输入框跟着问候语走。 */}
          <div className="composer-dock absolute inset-x-0 bottom-0">
            <div
              className="mx-auto max-w-full px-6 pb-4"
              style={{ width: columnWidth }}
            >
              {composer}
            </div>
          </div>
        </>
      ) : (
        // 空态：整块（问候语 + 输入框）垂直居中。`pb-16` 让视觉重心略高于
        // 几何中心 —— 完全居中看起来会偏低。
        // `overflow-y-auto` 兜住矮屏（390px）：Grid 的 `place-items-center` 在
        // 内容超高时是正常从顶部滚，不像 Flex 的 `justify-content:center`
        // 会把上端裁掉。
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
 * 列的一侧拖拽带。
 *
 * 不用按住的边框，而是一条**悬停才出现**的细条：常态下它必须看起来像没有
 * 边界，否则每一页左右各多一根竖线，把「一层纸」的观感切碎。命中区比那条
 * 细条宽得多（16px），否则抓不住。
 *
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
 * 空态下方的示例（只在"任务"档给）。
 *
 * 示例只在任务档给：那一档要做的事是具体的（查知识库、读文件、算数），
 * 用户需要知道"它到底能干什么"；"对话"档就是聊天，给三条示例反而让这页
 * 看起来像一个通用聊天框 —— 而它本来不是。
 *
 * 位置从「问候语和输入框之间」挪到**输入框下面**：新版布局要求输入框紧贴
 * 问候语（`mt-7`），夹在中间会把那 28px 的间距撑成一大块。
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
  // Hook 必须在任何早退之前调用：用户消息那条分支会 `return`，
  // 把 useThinking() 放在后面就成了条件调用 Hook。
  const showThinking = useThinking()

  if (turn.role === "user") {
    // 用户消息：右对齐淡底气泡。宽度上限 85% —— 再宽就和助手正文一样长了，
    // 读起来分不清"我说的"和"它说的"。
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

  // 助手：不套气泡、不带头部行 —— 一条消息直接就是正文。
  //
  // 试过照参考图加「模型名 + 几秒前」，去掉了：这里一条回复只有一个来源，
  // 头部那行信息在整页里重复出现，读起来像噪声；模型名与耗时本来就在底部
  // 元信息行里，时间对「刚发的一条」也没有判断价值。参考图是给多智能体
  // 场景设计的（每条消息可能来自不同 agent），这里没有那个问题。
  const awaitingFirstToken = turn.content.length === 0
  // 推理模型先吐几十片思考、正文要等 0.8–2.0 秒才出现。这段时间把思考内容
  // 显示出来：内容本身不重要，重要的是「它在动」 —— 否则屏幕上只有一句
  // "正在输入"，看起来就像卡住了。
  const thinking = turn.reasoning?.trim() ?? ""
  // 轨迹只来自 Agent 路径。`steps` 为空（或不在 agent 模式下）时组件本身
  // 返回 null，所以这里不必再判断 mode。
  const steps = turn.meta?.steps ?? []
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {/* 轨迹在正文**上方**：过程发生在答案之前，顺序上更自然；而收起时只有
          一行，不会把正文推下去。展开后才占版面 —— 那是用户的主动选择。 */}
      <ToolSteps steps={steps} stopReason={turn.meta?.stopReason} />
      {showThinking && thinking.length > 0 ? (
        <ThinkingBlock text={thinking} streaming={isLast && awaitingFirstToken} />
      ) : null}
      {awaitingFirstToken ? (
        showThinking && thinking.length > 0 ? null : (
          // 等第一个字：不打裸 Spinner，改成一串会走动的光（`shimmer`）。
          // 转圈在这里是错的信息 —— 请求已经回来了，正在长的是文字。
          <p className="text-muted-foreground flex items-center gap-2 text-[13.5px]">
            <ShimmerLabel active className="relative inline-block leading-none">
              正在输入
            </ShimmerLabel>
          </p>
        )
      ) : (
        // 助手正文**不套气泡**：直排、可选中、可换行。行高 1.8 是中文的
        // 舒适值（1.5 会显得挤，2.0 又太散）—— 这些排版参数搬进了
        // `MarkdownText`，因为它要同时管住段间距和代码块的内边距。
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

/** 复制按钮：点完变成对勾，1.5 秒复原。
 *
 * `variant="ghost"` 是必须的：`<Button>` 默认 `variant="default"`，那是
 * `bg-primary`（深色实心）。`ghostButton` 这个配方本身只写 hover 态、不写
 * 静止态背景，于是默认变体的 `bg-primary` 会赢 —— 结果就是两个 28px 的
 * 黑色实心圆，和 demo 里「淡灰圆形按钮」完全不是一个东西。
 * ghost 变体不设背景色，静止态才透出页面底色，hover 才按 `ghostButton`
 * 的 `hover:bg-foreground/[0.06]` 出淡灰。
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
 * 顶部那两档模式：对话 / 任务。
 *
 * 为什么是"两档"而不是"一个开关"：开关只能表达"开/关"，读者要在脑子里先记住
 * 关的时候是什么行为。两档各自有名字，用户在按下去之前就知道会发生什么。
 *
 * 为什么不用 `Tabs`：`Tabs` 的语义是"切内容面板"，这里切的是**同一页的行为**，
 * 面板没变。用 `role="group"` + `aria-pressed`，屏幕阅读器会念成"按下/未按下
 * 的按钮组"，这才是实际语义。
 *
 * 观感照 `TabsList` 那套分段控件：外壳是 `bg-foreground/[0.03]` 的药丸，
 * 选中的那档是再深一档的前景底 + `text-foreground` —— 一眼能看出"当前在哪一档"，
 * 但不加阴影、不换底色（药丸嵌在输入框上方，凸起来会和输入框抢层次）。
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
  const optionClass = (active: boolean) =>
    cn(
      "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] transition-colors duration-150 motion-reduce:transition-none",
      "disabled:pointer-events-none disabled:opacity-50",
      // 选中 = 再深一档的前景底，不换底色也不加阴影：外壳已经是
      // `bg-foreground/[0.03]`，选中项用 `/[0.06]` 压上去就够了，
      // 靠 `text-foreground` vs `text-muted-foreground` 分清前后。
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
 * 一行小灰字：方式 / 输出量 / 用量 / 模型。
 *
 * 耗时移到操作行去显示了（见 `TurnRow`），这里不再重复。
 */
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
  // 压缩过就必须说一声。用户看不到的是一次「压缩」，能看到的只是模型忽然
  // 记得/不记得某段内容 —— 没有这个角标，任何一次「它怎么忘了」都只能靠猜。
  // 放在元信息行而不是 `ToolSteps` 里，是因为那条折叠区在没有工具调用的
  // 轮次（纯流式 / 非流式）根本不渲染，而压缩在三种模式下都会发生。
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
