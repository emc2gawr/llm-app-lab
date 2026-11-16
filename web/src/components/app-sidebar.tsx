/**
 * 侧栏：品牌 → 页面导航（知识库/检索/问答）→ 新对话 → 话题列表 → 底部设置。
 *
 * ## 顺序为什么是这样（2026-11 布局重做）
 *
 * 之前的顺序是「品牌 → 新话题 → 5 个页面导航 → 话题列表 → 页脚」。新布局
 * 照用户给定的参考图调整成两段式：
 *
 * 1. **页面导航在上**，只三页（知识库 / 检索 / 问答）—— 这三页是「工具」，
 *    用户是主动去用的；
 * 2. 一条分隔线；
 * 3. **对话相关在下**：「新对话」+ 话题列表 —— 这一块是「内容」，它会一直
 *    变长，放在下面才有生长的余地。
 *
 * 「对话」页因此不再是一个导航项：它由「新对话」和话题条目进入（点哪条就
 * 回到哪一对话）。这是参考图的组织方式，也更符合实际使用 —— 用户几乎不会
 * 想「打开对话页」，而是想「打开某一通对话」。
 *
 * 「运行状态」那一页已经删掉了（2026-11-16）：它的主体「用量与账单」成了
 * 设置弹窗里的一个分区，见 `features/usage/usage-section.tsx`。日常三页之外
 * 的一切配置与运营信息都收在页脚那个「设置」按钮后面 —— 点一下直接开弹窗，
 * 没有中间菜单。
 *
 * 窄屏没有侧栏（它是覆盖式抽屉），页面导航由 `MobileTabBar` 承担。
 *
 * ## 对齐
 *
 * 所有「可点的一行」共用 `row` 常量，左内边距因此严格一致：
 *
 * ```
 * 父容器 px-2 (8px) + 行 px-2.5 (10px) = 18px   ← 图标列起点
 *     + 图标 size-4 (16px) + gap-2 (8px) = 42px ← 标签列起点
 * ```
 *
 * 品牌行在 `SidebarHeader` 里自己用 `px-3`，比导航行多 4px —— 它上面是
 * 一个 `size-6` 的方块而不是 `size-4` 图标，靠内边距把方块的中线对到图标
 * 列上反而不齐，所以让品牌行自成一条基线（参考图也是这样）。
 */

import {
  BoxIcon,
  DatabaseIcon,
  MessageSquarePlusIcon,
  MessageSquareQuoteIcon,
  SearchIcon,
} from "lucide-react"

import { NavUser } from "@/components/nav-user"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  useSidebar,
} from "@/components/ui/sidebar"
import { useChatWorkspace } from "@/features/chat/chat-workspace-context"
import { ChatSessionNav } from "@/features/chat/chat-session-list"
import type { TabId } from "@/lib/tabs"
import { cn } from "cn"

/**
 * 侧栏里所有可点行的公共配方。改这一处就是改整列（对齐靠共享同一个内边距）。
 *
 * - `h-8` 行高 + `rounded-xl`：平铺行，不是「每项一个小圆角块」；
 * - `p-0 px-2.5`：基件的 `p-2` 是全向内边距，配上 `h-8` 会把 13px 文字的行盒
 *   挤到 16px 可用高度然后被 `overflow-hidden` 裁掉。先清零再给左右，纵向
 *   交给 `h-8` + `items-center` 居中；
 * - `text-muted-foreground` → `hover:text-foreground`：安静态靠颜色降级；
 * - `data-active:*` 覆盖 shadcn 基件的 `bg-sidebar-accent`，把选中态换成
 *   前景透明度（`data-active` 由 `SidebarMenuButton` 的 `isActive` 打上）；
 * - `data-active:font-normal` 抵掉基件的 `data-active:font-medium`：这套
 *   设计里选中态靠底色，不靠加粗（层级只用 medium 一档）。
 */
const row =
  "h-8 gap-2 rounded-xl p-0 px-2.5 text-[13px] text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground active:bg-foreground/[0.04] active:text-foreground data-active:bg-foreground/[0.06] data-active:font-normal data-active:text-foreground"

/**
 * 只在侧栏出现的三个页面。顺序即显示顺序。
 *
 * 「对话」不在这里（由「新对话」与话题条目进入），「运行状态」也不在这里
 * （收进页脚设置菜单）。理由见文件头。
 */
const NAV = [
  { id: "knowledge" as const, title: "知识库", icon: DatabaseIcon },
  { id: "search" as const, title: "检索", icon: SearchIcon },
  { id: "ask" as const, title: "问答", icon: MessageSquareQuoteIcon },
]

type AppSidebarProps = React.ComponentProps<typeof Sidebar> & {
  activeTab: TabId
  onSelectTab: (tab: TabId) => void
}

export function AppSidebar({
  activeTab,
  onSelectTab,
  ...props
}: AppSidebarProps) {
  const { startNew } = useChatWorkspace()
  // 窄屏时侧栏是覆盖层抽屉：点完「新对话」必须把它收起来，
  // 否则用户看见的还是那个挡在聊天区上面的抽屉。宽屏时 setOpenMobile
  // 是个空操作（`openMobile` 只在 `isMobile` 为真时被读）。
  const { setOpenMobile } = useSidebar()

  return (
    <Sidebar collapsible="icon" {...props}>
      <SidebarHeader className="gap-0 px-2 pt-2 pb-1">
        {/* 品牌行：`size-6` 的 ink 方块 + 名字 + 右侧「新对话」图标按钮。
            新对话从一整行降级成右上角一个图标 —— 它在话题列表上方另有
            一整行（见下），这里只是给"随手就开一个新对话"留一个更快的入口。
            参考图就是这么排的：品牌行只有 h-12，多一行文字会让它显得松。 */}
        <div className="flex h-9 items-center gap-2 px-1">
          {/* 指向根路径：生产环境静态产物挂在 /app 下，后端会把 / 重定向过去。 */}
          <a
            href="/"
            className="flex min-w-0 items-center gap-2 rounded-lg py-1 pr-1 transition-colors duration-200 hover:opacity-80 motion-reduce:transition-none"
          >
            <div className="grid size-6 shrink-0 place-items-center rounded-lg bg-foreground text-background">
              <BoxIcon className="size-3.5" />
            </div>
            <span className="truncate font-medium text-[13px] tracking-tight">
              LLM App Lab
            </span>
          </a>
          <button
            type="button"
            title="新对话"
            aria-label="新对话"
            onClick={() => {
              setOpenMobile(false)
              startNew()
            }}
            className="ml-auto grid size-7 shrink-0 place-items-center rounded-full text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none"
          >
            <MessageSquarePlusIcon className="size-4" />
          </button>
        </div>
      </SidebarHeader>

      <SidebarContent className="overflow-hidden">
        {/* 页面导航**不带分组标题**：三个页面名一眼就能看出来是什么，
            加一行「导航」只会多占 20px 而不提供信息。参考图也没有。 */}
        <SidebarGroup className="shrink-0 py-0">
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              {NAV.map((item) => {
                const Icon = item.icon
                // 折叠成图标栏时 <span> 会被隐藏，此时 tooltip 是唯一的
                // 可读标签，所以它必须始终传。
                return (
                  <SidebarMenuItem key={item.id}>
                    <SidebarMenuButton
                      isActive={activeTab === item.id}
                      tooltip={item.title}
                      className={row}
                      onClick={() => {
                        onSelectTab(item.id)
                      }}
                    >
                      <Icon />
                      <span>{item.title}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                )
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        {/* 分隔线：往上是"工具"，往下是"内容"。 */}
        <div className="mx-2 my-1 h-px shrink-0 bg-border/60" />

        {/* 新对话：整行动作，在话题列表正上方 —— 新建之后新条目就出现在
            它下面，动作和结果在同一个方向上。 */}
        <SidebarGroup className="shrink-0 py-0">
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              <SidebarMenuItem>
                <SidebarMenuButton
                  isActive={activeTab === "chat"}
                  tooltip="新对话"
                  className={cn(row, "text-foreground/80")}
                  onClick={() => {
                    setOpenMobile(false)
                    startNew()
                    onSelectTab("chat")
                  }}
                >
                  <MessageSquarePlusIcon />
                  <span>新对话</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        {/* 话题列表：自己滚，占据剩下的高度 */}
        <ChatSessionNav />
      </SidebarContent>

      <SidebarFooter className="border-border/60 border-t p-2">
        {/* `NavUser` 只做一件事：打开设置弹窗（且自己负责先收起窄屏抽屉，
            见那边的头注释）。它不切页，所以没有回调透传。 */}
        <NavUser />
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
