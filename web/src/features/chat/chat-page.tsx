/**
 * ① 对话页 —— 开放布局的聊天界面。
 *
 * 布局按「对话产品」的样子来（参考火山方舟的体验页），不是运维控制台：
 * - 整页没有边框大盒子，对话区就是页面本身，内容居中一列（max-w-3xl）；
 * - 只有用户消息是灰底气泡，助手回答是正文（可选中、可换行、无边框）；
 * - 输入框常驻底部、浮起一层，不随消息滚走；
 * - 元信息压成一行小灰字，不占版面；
 * - 空对话时示例提示词贴在输入框上方，点一下就能发。
 *
 * 两种发送方式都留着（交接文档 §8.1 要求）：圆形箭头 = 流式，输入框左下的
 * 「非流式」= 一次性返回。这是唯一能当场对照「流式逐字到达 / 非流式一次给全」
 * 的地方，删掉任何一个这页就从对照实验退化成聊天框。两条路径都记用量。
 *
 * 流式路径的三个坑（都是踩过的）：
 * 1. `: ping` 心跳注释行必须跳过 —— `JSON.parse("ping")` 会抛；
 * 2. 请求号只在响应头 `X-Request-ID` 里，响应体全是 chunk；
 * 3. 中途停止要 `AbortController`，并保留已经收到的文本。
 */

import { useEffect, useRef, useState } from "react"
import {
  ArrowUpIcon,
  CheckIcon,
  CopyIcon,
  RotateCcwIcon,
  SquareIcon,
} from "lucide-react"

import { StateError } from "@/components/state"
import { Bubble, BubbleContent } from "@/components/ui/bubble"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { useChat, type ChatTurn, type TurnMeta } from "@/features/chat/use-chat"
import {
  DEFAULT_MODEL_VALUE,
  useModelCatalog,
} from "@/features/chat/use-model-catalog"
import { useAppState } from "@/lib/app-state"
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
  const { setSettingsOpen } = useAppState()
  const { state, turns, busy, sendStream, sendOnce, stop, clear, rewindTo } = useChat()
  // 模型清单来自 /v1/models；拉不到不影响发消息（不选就走默认部署）。
  const catalog = useModelCatalog()
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT)
  const listRef = useRef<HTMLDivElement | null>(null)

  // 新内容到达时贴住底部。这里只写 DOM（scrollTop），不 setState，
  // 所以不受 set-state-in-effect 那条 lint 影响。
  useEffect(() => {
    const node = listRef.current
    if (node) {
      node.scrollTop = node.scrollHeight
    }
  }, [turns])

  const selectedModel = catalog.selected
  const canSend = prompt.trim().length > 0 && !busy
  const sendingStream = state.phase === "sending" && state.mode === "stream"
  const sendingOnce = state.phase === "sending" && state.mode === "once"

  function submitStream() {
    if (!canSend) {
      return
    }
    void sendStream(prompt, selectedModel)
    // 发出去就清空输入框：聊天产品的输入框是"待发"区域，不是历史记录。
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

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 顶栏已经写着「对话」，视觉上不再重复标题；但页面对读屏软件要有 h1 */}
      <h1 className="sr-only">对话</h1>

      {/* 只在有内容时出现「清空」 */}
      {turns.length > 0 ? (
        <div className="flex justify-end pb-1">
          <Button variant="ghost" size="sm" onClick={clear} disabled={busy}>
            清空
          </Button>
        </div>
      ) : null}

      {/* 对话区：唯一会滚动的地方，内容居中一列 */}
      <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 py-4">
          {turns.length === 0 ? (
            <p className="py-16 text-center text-muted-foreground text-sm">
              开始新的对话
            </p>
          ) : (
            turns.map((turn, index) => (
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
            ))
          )}
        </div>
      </div>

      {/* 输入区：常驻底部 */}
      <div className="shrink-0 pt-2">
        <div className="mx-auto w-full max-w-3xl">
          {state.phase === "error" ? (
            <div className="pb-2">
              <StateError
                error={state.error}
                onRetry={submitStream}
                onOpenToken={() => setSettingsOpen(true)}
              />
            </div>
          ) : null}

          {turns.length === 0 ? (
            <div className="flex flex-wrap items-center gap-1.5 pb-2">
              {EXAMPLES.map((text) => (
                <Button
                  key={text}
                  type="button"
                  variant="ghost"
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
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={!canSend}
                  title="一次性返回，含 token 与成本"
                  onClick={() => {
                    void sendOnce(prompt, selectedModel)
                    setPrompt("")
                  }}
                >
                  {sendingOnce ? <Spinner /> : null}
                  非流式
                </Button>
                <ModelPicker
                  catalog={catalog.state}
                  selected={selectedModel}
                  onSelect={catalog.setSelected}
                />
                <span className="ml-auto text-muted-foreground text-xs tabular-nums">
                  {prompt.trim().length > 0 ? `${prompt.trim().length} 字` : ""}
                </span>
                {busy ? (
                  <Button
                    type="button"
                    variant="secondary"
                    size="icon-sm"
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

/**
 * 模型选择器。三种状态都在同一个尺寸里：加载中是禁用态的文字，
 * 失败时只有「默认模型」一项可选（对话照常能发），成功时列出全部模型。
 *
 * 为什么不在这里做「分组 + 搜索」：模型少的时候搜索框比列表还占地方，
 * 而 `Select` 自带键盘导航与类型前跳。真到几十个再加。
 */
function ModelPicker({
  catalog,
  selected,
  onSelect,
}: {
  catalog: ReturnType<typeof useModelCatalog>["state"]
  selected: string
  onSelect: (next: string) => void
}) {
  const disabled = catalog.phase === "loading"
  // 选中项可能已经从清单里消失（provider 被删了），此时 Select 会显示空白。
  // 用哨兵值兜住，保证任何时候都有一个合法值。
  const value = selected && catalog.phase === "ready" &&
    catalog.models.some((item) => item.id === selected)
    ? selected
    : DEFAULT_MODEL_VALUE

  return (
    <Select
      value={value}
      onValueChange={onSelect}
      disabled={disabled}
    >
      <SelectTrigger
        size="sm"
        className="max-w-44"
        aria-label="选择模型"
        title="选择模型"
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={DEFAULT_MODEL_VALUE}>默认模型</SelectItem>
        {catalog.phase === "ready"
          ? catalog.models.map((item) => (
              <SelectItem key={item.id} value={item.id}>
                {item.id}
              </SelectItem>
            ))
          : null}
      </SelectContent>
    </Select>
  )
}
