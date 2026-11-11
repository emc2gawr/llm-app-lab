/**
 * 对话页左侧的会话列表（常驻列）。
 *
 * 布局决定（交接文档 §0.3 记过「5 tab 被推翻两次最终 4 页」）：会话列表**不做**
 * 第五个 tab、也不做成侧栏的二级菜单，而是对话页自己的左列。理由是这三者的
 * 存活期不同 —— 左侧导航是「工作区」（对话/检索/问答/运行），会话是「某一页里的
 * 一堆数据」。把数据塞进导航会让「我在哪一页」变模糊；做成第二级导航则要用户
 * 先展开再选，比直接看见慢一步。
 *
 * 窄屏（<md）收进一个 Sheet：390px 下再分一列出来，对话区只剩 150px，没法读。
 */

import { useEffect, useRef, useState } from "react"
import {
  CheckIcon,
  LoaderCircleIcon,
  MessageSquareIcon,
  PencilIcon,
  PlusIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import type { SessionListState } from "@/features/chat/use-chat-sessions"
import { formatInt } from "@/lib/format"
import type { ConversationSummary } from "@/lib/api"
import { cn } from "cn"

/** `updated_at`（ISO 字符串）→ 侧栏那一行右边的小字。 */
function formatUpdated(raw: string): string {
  const time = new Date(raw)
  if (Number.isNaN(time.getTime())) {
    return ""
  }
  const now = Date.now()
  const diff = now - time.getTime()
  const minute = 60_000
  const hour = 60 * minute
  const day = 24 * hour
  // 一周之内说「几分钟前」比说具体日期有用：这些是"我刚才聊的"。
  if (diff < minute) {
    return "刚刚"
  }
  if (diff < hour) {
    return `${Math.floor(diff / minute)} 分钟前`
  }
  if (diff < day) {
    return `${Math.floor(diff / hour)} 小时前`
  }
  if (diff < 7 * day) {
    return `${Math.floor(diff / day)} 天前`
  }
  return time.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" })
}

export function ChatSessionList({
  state,
  activeId,
  loadingId,
  savingId,
  onSelect,
  onCreate,
  onRename,
  onDelete,
  onRetry,
  className,
}: {
  state: SessionListState
  /** 当前正在聊的会话；还没有 id（空对话）时为 null。 */
  activeId: string | null
  loadingId: string | null
  savingId: string | null
  onSelect: (conversationId: string) => void
  onCreate: () => void
  onRename: (conversationId: string, title: string) => void
  onDelete: (conversationId: string) => void
  onRetry: () => void
  className?: string
}) {
  return (
    <div className={cn("flex min-h-0 flex-col gap-2", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium text-muted-foreground text-xs">会话</span>
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          onClick={onCreate}
          title="新建对话"
        >
          <PlusIcon />
          新建
        </Button>
      </div>

      {state.phase === "loading" ? (
        <p className="flex items-center gap-1.5 px-1 py-2 text-muted-foreground text-xs">
          <Spinner className="size-3" />
          正在读取会话…
        </p>
      ) : null}

      {state.phase === "error" ? (
        // 列表读不出来不挡住聊天：下面就是一句说明 + 一个重试按钮，
        // 输入框在右侧照常能用。
        <div className="flex flex-col gap-1 rounded-lg border border-dashed px-2 py-2">
          <p className="text-muted-foreground text-xs">
            会话列表没读出来（{state.error.displayMessage}）
          </p>
          <p className="text-muted-foreground text-xs">
            不影响聊天，只是这些对话暂时看不到。
          </p>
          <Button variant="outline" size="xs" className="self-start" onClick={onRetry}>
            重试
          </Button>
        </div>
      ) : null}

      {state.phase === "ready" ? (
        state.sessions.length === 0 ? (
          <p className="px-1 py-2 text-muted-foreground text-xs">
            还没有存下来的对话。发出第一条消息就会自动保存。
          </p>
        ) : (
          <ul className="-mx-1 flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-1">
            {state.sessions.map((session) => (
              <SessionRow
                key={session.id}
                session={session}
                active={session.id === activeId}
                loading={session.id === loadingId}
                saving={session.id === savingId}
                onSelect={onSelect}
                onRename={onRename}
                onDelete={onDelete}
              />
            ))}
          </ul>
        )
      ) : null}
    </div>
  )
}

function SessionRow({
  session,
  active,
  loading,
  saving,
  onSelect,
  onRename,
  onDelete,
}: {
  session: ConversationSummary
  active: boolean
  loading: boolean
  saving: boolean
  onSelect: (conversationId: string) => void
  onRename: (conversationId: string, title: string) => void
  onDelete: (conversationId: string) => void
}) {
  // 三态：正常 / 改名 / 确认删除。
  //
  // 不用 `window.confirm`：深色主题下它是白底，跟整页割裂；而且它是个模态，
  // 一次误触就得先关掉它。行内二次确认的写法与提供商列表保持一致。
  const [mode, setMode] = useState<"idle" | "rename" | "confirm">("idle")
  const [draft, setDraft] = useState(session.title)
  const inputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (mode === "rename") {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [mode])

  const title = session.title.trim() || "未命名对话"

  function commitRename() {
    const next = draft.trim()
    if (!next || next === session.title) {
      setMode("idle")
      return
    }
    onRename(session.id, next)
    setMode("idle")
  }

  if (mode === "rename") {
    return (
      <li className="flex items-center gap-1 rounded-lg border border-ring px-1.5 py-1.5">
        <input
          ref={inputRef}
          value={draft}
          maxLength={120}
          aria-label="会话标题"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault()
              commitRename()
            }
            if (event.key === "Escape") {
              setDraft(session.title)
              setMode("idle")
            }
          }}
          // 原生 input 而不是 <Input>：这里要的是"就地编辑"的行内观感，
          // ui/input.tsx 的 h-8 + 边框会把这一行撑高、与相邻行错位。
          className="min-w-0 flex-1 rounded border-0 bg-transparent px-1 py-0.5 text-sm outline-none"
        />
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label="保存标题"
          title="保存"
          onClick={commitRename}
        >
          <CheckIcon />
        </Button>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label="取消改名"
          title="取消"
          onClick={() => {
            setDraft(session.title)
            setMode("idle")
          }}
        >
          <XIcon />
        </Button>
      </li>
    )
  }

  return (
    <li
      className={cn(
        "group flex items-center gap-1 rounded-lg px-1.5 py-1.5",
        active ? "bg-muted" : "hover:bg-muted/60"
      )}
    >
      <button
        type="button"
        className="flex min-w-0 flex-1 flex-col items-start gap-0.5 text-left"
        onClick={() => onSelect(session.id)}
        aria-current={active ? "true" : undefined}
      >
        <span className="flex w-full min-w-0 items-center gap-1.5">
          {loading ? (
            <LoaderCircleIcon className="size-3 shrink-0 animate-spin text-muted-foreground" />
          ) : (
            <MessageSquareIcon className="size-3 shrink-0 text-muted-foreground" />
          )}
          <span className="truncate text-sm">{title}</span>
          {saving && active ? (
            <span className="shrink-0 text-muted-foreground text-xs">保存中</span>
          ) : null}
        </span>
        <span className="flex w-full items-center gap-1.5 text-muted-foreground text-xs tabular-nums">
          <span>{formatUpdated(session.updated_at)}</span>
          {session.message_count > 0 ? (
            <span>· {formatInt(session.message_count)} 条</span>
          ) : null}
        </span>
      </button>

      {mode === "confirm" ? (
        <div className="flex shrink-0 items-center gap-0.5">
          <Button
            variant="destructive"
            size="xs"
            onClick={() => {
              onDelete(session.id)
              setMode("idle")
            }}
          >
            删除
          </Button>
          <Button variant="ghost" size="xs" onClick={() => setMode("idle")}>
            取消
          </Button>
        </div>
      ) : (
        // 常驻显示而不是 hover 才出现：触摸屏没有 hover，`group-hover` 会把
        // 这两个按钮变成永远点不到（窄屏恰好是收进 Sheet 的那档，更够不着）。
        <div className="flex shrink-0 items-center gap-0.5">
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={`重命名 ${title}`}
            title="重命名"
            onClick={() => {
              setDraft(session.title)
              setMode("rename")
            }}
          >
            <PencilIcon />
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={`删除 ${title}`}
            title="删除"
            onClick={() => setMode("confirm")}
          >
            <Trash2Icon />
          </Button>
        </div>
      )}
    </li>
  )
}

/**
 * 窄屏下的会话入口：一个按钮 + 一个 Sheet。
 *
 * 只在 `<md` 显示，宽屏用常驻列（见 `ChatPage`）—— 两处渲染同一份数据，
 * 但同一时刻只有一个可见，所以不会出现两份列表互相不同步。
 */
export function ChatSessionSheet({
  open,
  onOpenChange,
  children,
}: {
  open: boolean
  onOpenChange: (next: boolean) => void
  children: React.ReactNode
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="left" className="data-[side=left]:w-full! sm:max-w-xs">
        <SheetHeader>
          <SheetTitle>会话</SheetTitle>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col px-4">{children}</div>
      </SheetContent>
    </Sheet>
  )
}
