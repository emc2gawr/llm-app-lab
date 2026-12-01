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
 * 「返回聊天」的地址：生产同源用相对根路径；dev 下两个 Vite 进程（5173/5174）要显式指回 5173。
 */
const CHAT_URL =
  import.meta.env.DEV ? `http://${window.location.hostname}:5173/app/` : "/app/"

/** 行配方与 `components/app-sidebar.tsx` 的 `row` 同源；改视觉语言时两处同步改。 */
const row =
  "h-8 gap-2 rounded-xl p-0 px-2.5 text-[13px] text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground active:bg-foreground/[0.04] active:text-foreground data-active:bg-foreground/[0.06] data-active:font-normal data-active:text-foreground"

export function ConsoleSidebar({
  active,
  onSelect,
}: {
  active: ConsoleRoute
  onSelect: (route: ConsoleRoute) => void
}) {
  // 窄屏侧栏是覆盖式抽屉，点完导航要收起；宽屏下 `setOpenMobile` 是空操作。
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
