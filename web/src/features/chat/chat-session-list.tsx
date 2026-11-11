/**
 * 侧栏里的「话题」区块 —— 多对话管理的入口。直接读 `useChatWorkspace()`。
 *
 * **W6.5 补 4 的结构性改动**：这一块原来在对话页里，是页面自己的左列
 * （`w-56` 的 `aside`）。挪进主导航侧栏之后不再与对话区抢宽度，也让「话题」
 * 与「页面」处在同一个导航体系里 —— 参考图（LobeChat）就是这么放的。
 *
 * 三条结构照抄参考图：
 * 1. 「开启新话题」是**侧栏顶部的整行动作**（在 `app-sidebar.tsx` 的 header
 *    里），不是列表头一个小按钮。新建是这一列最常做的动作，它该在列表生长
 *    的方向上，而不是缩在角落。
 * 2. 列表上面有一个**「话题 N ▾」区块头**，可以折叠整块。列表不是永远都要
 *    占满侧栏 —— 只想看页面导航时把它收起来。
 * 3. 条目**按自然日分组**（今天 / 昨天 / 更早），组头也可折叠。
 *
 * 行本身只有「标题」和（选中时的）底色，其余信息全在 ⋯ 菜单里：一行承担的
 * 视觉元素越少，扫读越快。参考图里选中行是整行浅底、没有图标也没有条数。
 *
 * 窄屏不需要单独的 Sheet —— 侧栏本身在 `<md` 时就是一个 Sheet
 * （`ui/sidebar.tsx` 里 `isMobile` 分支），这一块作为它的子树自动出现在抽屉里。
 * 原来是「常驻列 + 窄屏 Sheet」两套，现在只有一套。
 */

import { useMemo, useState } from "react"
import {
  CheckIcon,
  ChevronRightIcon,
  EllipsisIcon,
  LoaderCircleIcon,
  PencilIcon,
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
  SidebarMenu,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar"
import { Spinner } from "@/components/ui/spinner"
import { useChatWorkspace } from "@/features/chat/chat-workspace-context"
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
 * `updated_at`（ISO 字符串）→ 菜单里那行小字。
 *
 * 分组已经把「哪一天」说清楚了，所以这里对今天/昨天的条目不必再说日期，
 * 只说时刻；更早的条目才需要日期。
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

  if (diff <= 0 || diff <= DAY_MS) {
    return hhmm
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

export function ChatSessionNav() {
  const {
    sessions,
    activeId,
    loadingId,
    savingId,
    openSession,
    renameSession,
    deleteSession,
    refreshSessions,
  } = useChatWorkspace()
  const { state: sidebarState, setOpenMobile } = useSidebar()
  // 折叠成图标栏时整块隐藏：图标栏里放不下一行标题，硬塞只会露出半截字。
  // `Sidebar` 的 collapsible="icon" 只给每个菜单按钮留 32px。
  const iconOnly = sidebarState === "collapsed"

  const todayStart = startOfToday()
  const groups = useMemo(
    () =>
      sessions.phase === "ready" ? groupByDay(sessions.sessions, todayStart) : [],
    [sessions, todayStart]
  )
  const total = sessions.phase === "ready" ? sessions.sessions.length : 0

  /** 整块「话题」是否收起。默认展开 —— 这是这个应用的主动作区。 */
  const [sectionOpen, setSectionOpen] = useState(true)
  /** 收起的日期分组标签集合。 */
  const [closedGroups, setClosedGroups] = useState<ReadonlySet<string>>(
    () => new Set<string>()
  )

  if (iconOnly) {
    return null
  }

  function toggleGroup(label: string) {
    setClosedGroups((current) => {
      const next = new Set(current)
      if (next.has(label)) {
        next.delete(label)
      } else {
        next.add(label)
      }
      return next
    })
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 区块头：chevron + 名字 + 条数。折叠时只剩它。 */}
      <button
        type="button"
        className="mx-2 mt-1 flex h-8 shrink-0 items-center gap-1 rounded-md px-2 text-sidebar-foreground/70 text-xs hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
        aria-expanded={sectionOpen}
        onClick={() => setSectionOpen((current) => !current)}
      >
        <span className="font-medium">话题</span>
        {total > 0 ? (
          <span className="tabular-nums">{formatInt(total)}</span>
        ) : null}
        <ChevronRightIcon
          className={cn(
            "ml-auto size-3.5 transition-transform duration-200",
            sectionOpen && "rotate-90"
          )}
        />
      </button>

      {sectionOpen ? (
        <div className="no-scrollbar flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-2 pb-2">
          {sessions.phase === "loading" ? (
            <p className="flex items-center gap-1.5 px-1 py-2 text-sidebar-foreground/70 text-xs">
              <Spinner className="size-3" />
              正在读取会话…
            </p>
          ) : null}

          {sessions.phase === "error" ? (
            // 列表读不出来不挡住聊天：这里就是一句说明 + 一个重试按钮，
            // 对话页的输入框照常能用。
            <div className="flex flex-col gap-1 rounded-lg border border-dashed px-2 py-2">
              <p className="text-sidebar-foreground/70 text-xs">
                话题列表没读出来（{sessions.error.displayMessage}）
              </p>
              <p className="text-sidebar-foreground/70 text-xs">
                不影响聊天，只是这些对话暂时看不到。
              </p>
              <Button
                variant="outline"
                size="xs"
                className="self-start"
                onClick={refreshSessions}
              >
                重试
              </Button>
            </div>
          ) : null}

          {sessions.phase === "ready" && total === 0 ? (
            <p className="px-1 py-2 text-sidebar-foreground/70 text-xs">
              还没有存下来的对话。发出第一条消息就会自动保存。
            </p>
          ) : null}

          {groups.map((group) => {
            const open = !closedGroups.has(group.label)
            return (
              <div key={group.label} className="flex flex-col">
                <button
                  type="button"
                  className="flex h-6 items-center gap-1 rounded px-1 text-sidebar-foreground/60 text-[11px] hover:text-sidebar-foreground"
                  aria-expanded={open}
                  onClick={() => toggleGroup(group.label)}
                >
                  <span>{group.label}</span>
                  <ChevronRightIcon
                    className={cn(
                      "size-3 transition-transform duration-200",
                      open && "rotate-90"
                    )}
                  />
                </button>
                {open ? (
                  <SidebarMenu className="gap-0.5">
                    {group.items.map((session) => (
                      <SessionRow
                        key={session.id}
                        session={session}
                        todayStart={todayStart}
                        active={session.id === activeId}
                        loading={session.id === loadingId}
                        saving={session.id === savingId}
                        onSelect={(session) => {
                          setOpenMobile(false)
                          openSession(session)
                        }}
                        onRename={renameSession}
                        onDelete={deleteSession}
                      />
                    ))}
                  </SidebarMenu>
                ) : null}
              </div>
            )
          })}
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
  onSelect: (session: ConversationSummary) => void
  onRename: (conversationId: string, title: string) => void
  onDelete: (conversationId: string) => void
}) {
  // 三态：正常 / 改名 / 确认删除。
  //
  // 不用 `window.confirm`：深色主题下它是白底，跟整页割裂；而且它是个模态，
  // 一次误触就得先关掉它。行内二次确认的写法与提供商列表保持一致。
  const [mode, setMode] = useState<"idle" | "rename" | "confirm">("idle")
  const [draft, setDraft] = useState(session.title)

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
      <SidebarMenuItem>
        <div className="flex items-center gap-1 rounded-md border border-sidebar-ring px-1 py-1">
          <input
            value={draft}
            maxLength={120}
            aria-label="话题标题"
            autoFocus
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
            // 原生 input 而不是 <Input>：这里要的是「就地编辑」的行内观感，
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
        </div>
      </SidebarMenuItem>
    )
  }

  return (
    <SidebarMenuItem>
      <div
        className={cn(
          "flex items-center rounded-md transition-colors",
          active
            ? "bg-sidebar-accent text-sidebar-accent-foreground"
            : "hover:bg-sidebar-accent/60"
        )}
      >
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-1.5 px-2 py-1.5 text-left text-sm"
          onClick={() => onSelect(session)}
          aria-current={active ? "true" : undefined}
          title={title}
        >
          <span className="min-w-0 flex-1 truncate">{title}</span>
          {loading ? (
            <LoaderCircleIcon className="size-3 shrink-0 animate-spin text-sidebar-foreground/60" />
          ) : null}
          {saving && active ? (
            <span className="shrink-0 text-sidebar-foreground/60 text-xs">
              保存中
            </span>
          ) : null}
        </button>

        {mode === "confirm" ? (
          <div className="flex shrink-0 items-center gap-0.5 pr-1">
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
          // ⋯ 常驻但很窄（20px）：两个图标按钮要占掉这一列 21% 的宽度，
          // 标题因此被截到只剩七八个字。收成一个之后标题不再截断。
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon-xs"
                className="mr-0.5 shrink-0 text-sidebar-foreground/60"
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
      </div>
    </SidebarMenuItem>
  )
}
