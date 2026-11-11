/**
 * 侧栏：品牌 → 开启新话题 → 两组导航 → 话题列表 → 模型提供商入口。
 *
 * **W6.5 补 4：多对话管理搬到这里了**。原来它是对话页里的一列（`aside w-56`），
 * 现在按参考图（LobeChat）的样子成为侧栏的一部分 —— 这样「话题」与「页面」
 * 处在同一个导航体系里，且不再和对话区抢宽度。
 *
 * 顺序照参考图：
 * 1. 品牌（header）
 * 2. **「开启新话题」整行动作** —— 新建是这一列最常做的事，它该在列表生长的
 *    方向上，而不是缩在列表头的一个小按钮里；
 * 3. 页面导航（两组：对话与检索 / 运行）；
 * 4. 「话题 N ▾」区块 + 按日期分组的会话条目（`ChatSessionNav`）；
 * 5. 底部模型提供商入口（`NavUser`）。
 *
 * 页面导航只有 5 项，没有二级导航，所以不用 `nav-main.tsx` 那套 Collapsible
 * 折叠结构（那是给"活动中心 / 模型 / 文档"这种多层菜单用的，套在 5 个平级
 * 页面上会显示一排点开只有一项的箭头）。
 *
 * `SidebarContent` 在这里被改成 `overflow-hidden`：话题列表要自己滚（它有
 * 折叠区块和日期分组），如果外层也滚，两个滚动条会打架 —— 外层滚一下、内层
 * 滚一下，用户永远找不到底部那个入口。导航组因此加 `shrink-0`，不许被话题
 * 列表挤扁。
 */

import { BoxIcon, MessageSquarePlusIcon } from "lucide-react"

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
import { TABS, type TabId } from "@/lib/tabs"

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
  // 窄屏时侧栏是覆盖层抽屉：点完「开启新话题」必须把它收起来，
  // 否则用户看见的还是那个挡在聊天区上面的抽屉。宽屏时 setOpenMobile
  // 是个空操作（`openMobile` 只在 `isMobile` 为真时被读）。
  const { setOpenMobile } = useSidebar()

  return (
    <Sidebar collapsible="icon" {...props}>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" asChild tooltip="LLM App Lab">
              {/* 指向根路径：生产环境静态产物挂在 /app 下，后端会把 / 重定向过去。 */}
              <a href="/">
                <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
                  <BoxIcon className="size-4" />
                </div>
                <div className="grid flex-1 text-left leading-tight">
                  <span className="truncate font-semibold text-sm">
                    LLM App Lab
                  </span>
                  <span className="truncate text-xs text-muted-foreground">
                    实验台
                  </span>
                </div>
              </a>
            </SidebarMenuButton>
          </SidebarMenuItem>
          {/* 开启新话题：整行动作，在品牌正下方。折叠成图标栏时只剩图标
              （`<span>` 被 sidebar.tsx 隐藏），靠 tooltip 说明。 */}
          <SidebarMenuItem>
            <SidebarMenuButton
              tooltip="开启新话题"
              onClick={() => {
                setOpenMobile(false)
                startNew()
              }}
            >
              <MessageSquarePlusIcon />
              <span>开启新话题</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent className="overflow-hidden">
        {/* 页面导航**不带分组标题**：这一版侧栏里只有 4 个页面，两组标题
            （「对话与检索」「运行」）加起来比导航项本身还占地方，而它要表达的
            区分（聊天类 / 运维类）在页面名上一眼就能看出来。分组标题只在
            「话题」区块上留一个，因为那才是真正需要区分的两块内容。
            参考图（LobeChat）也没有给导航分组加标题。 */}
        <SidebarGroup className="shrink-0">
          <SidebarGroupContent>
            <SidebarMenu>
              {TABS.map((tab) => {
                const Icon = tab.icon
                // 折叠成图标栏时 <span> 会被隐藏，此时 tooltip 是唯一的
                // 可读标签，所以它必须始终传。
                return (
                  <SidebarMenuItem key={tab.id}>
                    <SidebarMenuButton
                      isActive={activeTab === tab.id}
                      tooltip={tab.title}
                      onClick={() => {
                        onSelectTab(tab.id)
                      }}
                    >
                      <Icon />
                      <span>{tab.title}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                )
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        {/* 话题列表：自己滚，占据剩下的高度 */}
        <ChatSessionNav />
      </SidebarContent>

      <SidebarFooter>
        <NavUser />
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
