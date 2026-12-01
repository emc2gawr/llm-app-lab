/**
 * 侧栏：品牌 → 页面导航（知识库/检索/问答，三个「工具」）→ 分隔线 → 新对话 + 话题列表（「内容」）→ 页脚设置。
 * 「对话」不是导航项：由「新对话」与话题条目进入；窄屏没有侧栏（覆盖式抽屉），页面导航由 `MobileTabBar` 承担。
 * 所有可点行共用 `row` 常量，左内边距因此严格一致（父容器 px-2 + 行 px-2.5 = 18px 图标列起点）。
 */

import {
  DatabaseIcon,
  MessageSquarePlusIcon,
  MessageSquareQuoteIcon,
  SearchIcon,
} from "lucide-react"

import { Mustbknown } from "@/components/mustbknown"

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
 * 侧栏所有可点行的公共配方：`p-0 px-2.5` 而非基件的 `p-2`（全向内边距配 `h-8` 会把 13px 行盒挤到 16px 再被裁掉），
 * `data-active:*` 把选中态换成前景透明度、`font-normal` 抵掉基件的 `font-medium`（选中靠底色，不靠加粗）。
 */
const row =
  "h-8 gap-2 rounded-xl p-0 px-2.5 text-[13px] text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground active:bg-foreground/[0.04] active:text-foreground data-active:bg-foreground/[0.06] data-active:font-normal data-active:text-foreground"

/** 只在侧栏出现的三个页面，顺序即显示顺序（「对话」与「运行状态」都不在这里）。 */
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
  // 窄屏时侧栏是覆盖层抽屉：点完「新对话」必须收起，否则挡在聊天区上面；宽屏时 setOpenMobile 是空操作。
  const { setOpenMobile } = useSidebar()

  return (
    <Sidebar collapsible="icon" {...props}>
      <SidebarHeader className="gap-0 px-2 pt-2 pb-1">
        {/* 品牌行：MK 标 + 名字。只有这一件事 —— 新对话在话题列表上方
            自成一整行，品牌行再放一颗图标按钮是同一动作的第二个入口。 */}
        <div className="flex h-9 items-center gap-2 px-1">
          {/* 指向根路径：生产环境静态产物挂在 /app 下，后端会把 / 重定向过去。 */}
          <a
            href="/"
            aria-label="MustBknown"
            className="flex min-w-0 items-center gap-2 rounded-lg py-1 pr-1 transition-colors duration-200 hover:opacity-80 motion-reduce:transition-none"
          >
            <Mustbknown className="size-[22px] shrink-0" />
            <span className="truncate font-medium text-[13px] tracking-tight">
              MustBknown
            </span>
          </a>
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
                // 折叠成图标栏时 <span> 会被隐藏，tooltip 是唯一可读标签，必须始终传。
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
