/**
 * 侧栏：品牌 → 两组导航 → 后端连接状态。
 *
 * 这 5 项就是全部页面，没有二级导航。所以不用 `nav-main.tsx` 那套
 * Collapsible 折叠结构（那是给"活动中心 / 模型 / 文档"这种多层菜单用的，
 * 套在 5 个平级页面上会显示一排点开只有一项的箭头）。
 */

import { BoxIcon } from "lucide-react"

import { NavUser } from "@/components/nav-user"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
} from "@/components/ui/sidebar"
import { TAB_GROUPS, TABS, type TabId } from "@/lib/tabs"

type AppSidebarProps = React.ComponentProps<typeof Sidebar> & {
  activeTab: TabId
  onSelectTab: (tab: TabId) => void
}

export function AppSidebar({
  activeTab,
  onSelectTab,
  ...props
}: AppSidebarProps) {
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
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        {TAB_GROUPS.map((group) => {
          const items = TABS.filter((tab) => tab.group === group.id)
          if (items.length === 0) {
            return null
          }
          return (
            <SidebarGroup key={group.id}>
              <SidebarGroupLabel>{group.label}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {items.map((tab) => {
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
          )
        })}
      </SidebarContent>

      <SidebarFooter>
        <NavUser />
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
