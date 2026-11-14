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
import { field } from "@/components/assistant-ui/elements/surfaces"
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
      {/* 没有「话题 N」区块头：布局重做后侧栏顺序是「导航 → 新对话 → 话题列表」，
          上一个元素「新对话」本身已经是这一块的标题，再加一行「话题 12」会把
          真正要看的东西（今天有哪些对话）往下推 32px，而它只重复"这里放的是
          话题"这一件显然的事。总条数改由日期分组自己说明。
          日期分组仍可点折叠 —— 这个能力没有视觉入口（分组标题本来就一眼可读），
          但要保留：一个分组攒到几十条时，折叠是唯一能收起来的办法。 */}
      <div className="no-scrollbar flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-2 pt-0.5 pb-2">
        {sessions.phase === "loading" ? (
          <p className="flex items-center gap-1.5 px-2.5 py-2 text-[11px] text-muted-foreground">
            <Spinner className="size-3" />
            正在读取会话…
          </p>
        ) : null}

        {sessions.phase === "error" ? (
          // 列表读不出来不挡住聊天：这里就是一句说明 + 一个重试按钮，
          // 对话页的输入框照常能用。
          // 用 `field` 淡底而不是虚线边框：虚线框在这套语言里是空态的语汇，
          // 一条"读取失败"的提示不该长得像空态卡片。
          <div
            className={cn("flex flex-col gap-1 rounded-xl px-2.5 py-2", field)}
          >
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              话题列表没读出来（{sessions.error.displayMessage}）
            </p>
            <p className="text-[11px] text-muted-foreground/70 leading-relaxed">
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
          <p className="px-2.5 py-2 text-[11px] text-muted-foreground leading-relaxed">
            还没有存下来的对话。发出第一条消息就会自动保存。
          </p>
        ) : null}

        {groups.map((group) => {
          const open = !closedGroups.has(group.label)
          return (
            <div key={group.label} className="flex flex-col">
              <button
                type="button"
                className="flex h-6 items-center gap-1 rounded-lg px-2.5 text-[11px] text-muted-foreground/70 transition-colors duration-200 hover:text-foreground motion-reduce:transition-none"
                aria-expanded={open}
                onClick={() => toggleGroup(group.label)}
              >
                <span>{group.label}</span>
                <ChevronRightIcon
                  className={cn(
                    "size-3 transition-transform duration-200 motion-reduce:transition-none",
                    open && "rotate-90"
                  )}
                />
              </button>
              {open ? (
                <SidebarMenu className="gap-1">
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
        {/* 就地改名：整行换成一个 `field` 淡底输入，几何与普通行完全一致
            （`px-2.5 py-1.5` + `rounded-xl`），所以进入/退出编辑时列表不跳。
            用淡底而不是 `border-sidebar-ring` 的描边框：这套语言里"选中/活动"
            一律是底色，边框只属于 `paper` 那一档容器。 */}
        <div className="flex items-center gap-1 rounded-xl bg-foreground/[0.06] px-2.5 py-1.5">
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
            className="min-w-0 flex-1 rounded border-0 bg-transparent px-0 py-0 text-[13px] outline-none"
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
      {/* 平铺行：不是每项一个卡片，靠 `hover:bg-foreground/[0.04]` 标出可点。
          选中态 `bg-foreground/[0.06]` —— 所有状态都用前景透明度，不用
          `--sidebar-accent`（那是另一档底色，会让相邻两行看起来不属于同一层）。

          `group/row` 是给 ⋯ 按钮用的：桌面端它默认 `opacity-0`，悬停/聚焦该行
          才浮现。用 `md:` 前缀把「默认隐藏」限制在有 hover 的指针设备上 ——
          窄屏侧栏是个 Sheet，触摸屏没有 hover，那边它必须一直可见，
          否则删除/改名的入口在手机上等于不存在。 */}
      <div
        className={cn(
          "group/row flex items-center rounded-xl transition-colors duration-200 motion-reduce:transition-none",
          active
            ? "bg-foreground/[0.06] text-foreground"
            : "text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground"
        )}
      >
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-1.5 px-2.5 py-1.5 text-left text-[13px]"
          onClick={() => onSelect(session)}
          aria-current={active ? "true" : undefined}
          title={title}
        >
          <span className="min-w-0 flex-1 truncate">{title}</span>
          {loading ? (
            <LoaderCircleIcon className="size-3 shrink-0 animate-spin text-muted-foreground/70" />
          ) : null}
          {saving && active ? (
            <span className="shrink-0 text-[11px] text-muted-foreground/70">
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
          // ⋯ 平时不占视觉：桌面端悬停/聚焦该行才浮现，所以标题不再被两个
          // 图标按钮挤掉 21% 的宽度。选中行恒显示（那是用户正在看的那条）。
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon-xs"
                className={cn(
                  "mr-1 shrink-0 text-muted-foreground transition-opacity duration-200 group-hover/row:opacity-100 group-focus-within/row:opacity-100 focus-visible:opacity-100 motion-reduce:transition-none",
                  active ? "opacity-100" : "md:opacity-0"
                )}
                aria-label={`${title} 的更多操作`}
                title="更多操作"
              >
                <EllipsisIcon />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-44">
              <DropdownMenuLabel className="font-normal text-[11px] text-muted-foreground tabular-nums">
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
