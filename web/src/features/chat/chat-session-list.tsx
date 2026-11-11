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
 *
 * 三条结构照抄 LobeChat 的会话列表（参考图）：
 * 1. 「开启新话题」是列表**上方一整行的动作**，不是页头右侧一个小按钮 ——
 *    新建是这一列里最常做的动作，它该在列表生长的方向上，而不是缩在角落。
 * 2. 列表**按时间分组**（今天 / 昨天 / 更早）。会话多了之后，平铺 + 相对时间
 *    要求用户逐行读时间戳才能找回「上周那个」；分组给的是位置记忆。
 * 3. 行**不放图标、不放条数**。一行承担的视觉元素越少，扫读越快；条数属于
 *    打开之后才关心的信息，放在行上只会和标题抢注意力。
 */

import { useEffect, useRef, useState } from "react"
import {
  CheckIcon,
  EllipsisIcon,
  LoaderCircleIcon,
  PencilIcon,
  PlusIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import type { SessionListState } from "@/features/chat/use-chat-sessions"
import type { ConversationSummary } from "@/lib/api"
import { formatInt } from "@/lib/format"
import { cn } from "cn"

/** 一天的毫秒数。分组边界用「自然日」，不是「24 小时前」。 */
const DAY_MS = 24 * 60 * 60 * 1000

/** 起点：今天 00:00（本地时区）。 */
function startOfToday(): number {
  const now = new Date()
  return new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
}

/**
 * `updated_at`（ISO 字符串）→ 行右侧的小字。
 *
 * 分组已经把「哪一天」说清楚了，所以这里对今天/昨天的条目不必再说日期，
 * 只说时刻；更早的条目才需要日期。这样右侧那一列在多数行上是等宽的。
 */
function formatUpdated(raw: string, todayStart: number): string {
  const time = new Date(raw)
  if (Number.isNaN(time.getTime())) {
    return ""
  }
  const diff = todayStart - time.getTime()
  const hhmm = `${String(time.getHours()).padStart(2, "0")}:${String(
    time.getMinutes()
  ).padStart(2, "0")}`

  if (diff <= 0) {
    return hhmm // 今天
  }
  if (diff <= DAY_MS) {
    return hhmm // 昨天（时刻仍然有用）
  }
  return time.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" })
}

type Group = { label: string; items: ConversationSummary[] }

/**
 * 按自然日分组。三组足够：再细（本周 / 本月 / 更早）会让折叠区间变小、
 * 组标题反而比条目还多。
 */
function groupByDay(
  sessions: ConversationSummary[],
  todayStart: number
): Group[] {
  const today: ConversationSummary[] = []
  const yesterday: ConversationSummary[] = []
  const earlier: ConversationSummary[] = []

  for (const session of sessions) {
    const time = new Date(session.updated_at).getTime()
    // 解析不出来的按「更早」处理，不丢行 —— 丢行比错分组更糟。
    if (Number.isNaN(time)) {
      earlier.push(session)
    } else if (time >= todayStart) {
      today.push(session)
    } else if (time >= todayStart - DAY_MS) {
      yesterday.push(session)
    } else {
      earlier.push(session)
    }
  }

  return [
    { label: "今天", items: today },
    { label: "昨天", items: yesterday },
    { label: "更早", items: earlier },
  ].filter((group) => group.items.length > 0)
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
  const todayStart = startOfToday()
  const groups =
    state.phase === "ready" ? groupByDay(state.sessions, todayStart) : []
  const total = state.phase === "ready" ? state.sessions.length : 0

  return (
    <div className={cn("flex min-h-0 flex-col gap-1", className)}>
      <div className="flex items-center justify-between gap-2 px-1 pb-1">
        <span className="font-medium text-muted-foreground text-xs">话题</span>
        {total > 0 ? (
          <span className="text-muted-foreground text-xs tabular-nums">
            {total}
          </span>
        ) : null}
      </div>

      {/* 新建：整行动作，放在列表生长的方向顶上 */}
      <Button
        variant="ghost"
        size="sm"
        className="w-full justify-start text-muted-foreground"
        onClick={onCreate}
      >
        <PlusIcon />
        开启新话题
      </Button>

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
          <Button
            variant="outline"
            size="xs"
            className="self-start"
            onClick={onRetry}
          >
            重试
          </Button>
        </div>
      ) : null}

      {state.phase === "ready" && total === 0 ? (
        <p className="px-1 py-2 text-muted-foreground text-xs">
          还没有存下来的对话。发出第一条消息就会自动保存。
        </p>
      ) : null}

      {groups.length > 0 ? (
        <div className="-mx-1 flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-1 pt-1">
          {groups.map((group) => (
            <div key={group.label} className="flex flex-col gap-0.5">
              <span className="px-1.5 pb-0.5 text-muted-foreground text-[11px]">
                {group.label}
              </span>
              <ul className="flex flex-col gap-0.5">
                {group.items.map((session) => (
                  <SessionRow
                    key={session.id}
                    session={session}
                    todayStart={todayStart}
                    active={session.id === activeId}
                    loading={session.id === loadingId}
                    saving={session.id === savingId}
                    onSelect={onSelect}
                    onRename={onRename}
                    onDelete={onDelete}
                  />
                ))}
              </ul>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  )
}

function SessionRow({
  session,
  todayStart,
  active,
  loading,
  saving,
  onSelect,
  onRename,
  onDelete,
}: {
  session: ConversationSummary
  todayStart: number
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
        "flex items-center gap-0.5 rounded-lg pr-0.5",
        active ? "bg-muted" : "hover:bg-muted/60"
      )}
    >
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-1.5 px-1.5 py-1.5 text-left"
        onClick={() => onSelect(session.id)}
        aria-current={active ? "true" : undefined}
        title={title}
      >
        <span className="min-w-0 flex-1 truncate text-sm">{title}</span>
        {loading ? (
          <LoaderCircleIcon className="size-3 shrink-0 animate-spin text-muted-foreground" />
        ) : null}
        {saving && active ? (
          <span className="shrink-0 text-muted-foreground text-xs">保存中</span>
        ) : null}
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
        // 收回 ⋯ 菜单：常驻两个图标按钮要占掉这一列 21% 的宽度，而它们
        // 一年点不了几次 —— 标题因此被截到只剩七八个字。
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon-xs"
              className="shrink-0 text-muted-foreground"
              aria-label={`${title} 的更多操作`}
              title="更多操作"
            >
              <EllipsisIcon />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-44">
            <DropdownMenuLabel className="font-normal text-muted-foreground text-xs">
              {formatUpdated(session.updated_at, todayStart)} ·{" "}
              {formatInt(session.message_count)} 条
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={() => {
                setDraft(session.title)
                setMode("rename")
              }}
            >
              <PencilIcon />
              重命名
            </DropdownMenuItem>
            <DropdownMenuItem
              variant="destructive"
              onSelect={() => setMode("confirm")}
            >
              <Trash2Icon />
              删除
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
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
          <SheetTitle>话题</SheetTitle>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col px-4">{children}</div>
      </SheetContent>
    </Sheet>
  )
}
