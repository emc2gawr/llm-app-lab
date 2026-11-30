import { ArrowLeftIcon, GaugeIcon } from "lucide-react"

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
import { NAV_ITEMS, type ConsoleRoute } from "@/features/console/routes"

/**
 * 「返回聊天」的地址。
 *
 * 生产环境两个前端同源：聊天挂在 `/app/`、控制台挂在 `/console/`，所以用相对根路径。
 * 开发期它们跑在两个端口的两个 Vite 进程上（聊天 5173、控制台 5174），`/app/` 在
 * 5174 上不存在 —— 所以 dev 时显式指回 5173，与「设置 → 更多」里那段 dev 地址
 * 逻辑是同一件事。
 */
const CHAT_URL =
  import.meta.env.DEV ? `http://${window.location.hostname}:5173/app/` : "/app/"

/**
 * 可点的一行。与 `components/app-sidebar.tsx` 的 `row` 是同一套配方：
 * 父容器 `px-2` + 行 `px-2.5` = 18px 起始，图标 `size-4` + `gap-2` = 42px 标签起点。
 *
 * 这里**复制**而不 import：那个常量是聊天侧栏的私有实现细节，两个前后端各自演化时
 * 不该被一个 import 绑在一起。改视觉语言时两处要同步改（DESIGN.md 里有记录）。
 */
const row =
  "h-8 gap-2 rounded-xl p-0 px-2.5 text-[13px] text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground active:bg-foreground/[0.04] active:text-foreground data-active:bg-foreground/[0.06] data-active:font-normal data-active:text-foreground"

export function ConsoleSidebar({
  active,
  onSelect,
}: {
  active: ConsoleRoute
  onSelect: (route: ConsoleRoute) => void
}) {
  // 窄屏时侧栏是覆盖式抽屉：点完导航必须把它收起来，否则挡住刚切过去的页面。
  // 宽屏下 `setOpenMobile` 是空操作。
  const { setOpenMobile } = useSidebar()

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader className="gap-0 px-2 pt-2 pb-1">
        <div className="flex h-9 items-center px-1">
          <div className="flex min-w-0 items-center gap-2 py-1 pr-1">
            <div className="grid size-6 shrink-0 place-items-center rounded-lg bg-foreground text-background">
              <GaugeIcon className="size-3.5" />
            </div>
            <span className="truncate font-medium text-[13px] tracking-tight">
              网关管理台
            </span>
          </div>
        </div>
      </SidebarHeader>

      <SidebarContent className="overflow-hidden">
        <SidebarGroup className="shrink-0 py-0">
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon
                // 折叠成图标栏时 <span> 会被隐藏，tooltip 是唯一的可读标签。
                return (
                  <SidebarMenuItem key={item.id}>
                    <SidebarMenuButton
                      isActive={active === item.id}
                      tooltip={item.title}
                      className={row}
                      onClick={() => {
                        setOpenMobile(false)
                        onSelect(item.id)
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
      </SidebarContent>

      <SidebarFooter className="border-border/60 border-t p-2">
        <a
          href={CHAT_URL}
          className={`${row} flex items-center`}
          title="返回聊天页"
        >
          <ArrowLeftIcon className="size-4" />
          <span>返回聊天</span>
        </a>
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
