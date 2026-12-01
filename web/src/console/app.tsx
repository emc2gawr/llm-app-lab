import type { ComponentType } from "react"

import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { ConsoleSidebar } from "@/features/console/console-shell"
import { AuditPage } from "@/features/console/pages/audit-page"
import { BillingPage } from "@/features/console/pages/billing-page"
import { DashboardPage } from "@/features/console/pages/dashboard-page"
import { LogsPage } from "@/features/console/pages/logs-page"
import { ModelsPage } from "@/features/console/pages/models-page"
import { PlaygroundPage } from "@/features/console/pages/playground-page"
import { ProvidersPage } from "@/features/console/pages/providers-page"
import { SystemPage } from "@/features/console/pages/system-page"
import type { ConsoleRoute } from "@/features/console/routes"
import { navigate, useHashRoute } from "@/console/router"

/**
 * 路由 id → 页面组件。用 `Record<ConsoleRoute, ...>` 而不是普通的对象字面量：
 * 少写一页时 tsc 直接报「属性缺失」，不需要跑起来点一遍才发现点进去是空白。
 */
const PAGES: Record<ConsoleRoute, ComponentType> = {
  dashboard: DashboardPage,
  providers: ProvidersPage,
  models: ModelsPage,
  playground: PlaygroundPage,
  logs: LogsPage,
  billing: BillingPage,
  audit: AuditPage,
  system: SystemPage,
}

/**
 * 控制台外壳：左侧栏 + 右侧内容区。
 *
 * 结构和聊天页（`App.tsx`）保持一致，理由是同一套 `ui/sidebar.tsx` 的约束：
 * - `TooltipProvider` 必须包住整棵树：`SidebarMenuButton` 只要传了 `tooltip` 就会渲染
 *   Radix Tooltip，缺 Provider 直接抛错、整页白屏；
 * - `h-svh + overflow-hidden` 把外壳锁成视口高度，滚动交给内容区自己；
 * - 内容区 `mx-auto max-w-5xl` 控制阅读宽度，各页只管画自己的纸。
 */
export function ConsoleApp() {
  const route = useHashRoute()
  const Page = PAGES[route]

  return (
    <TooltipProvider>
      <SidebarProvider className="h-svh overflow-hidden">
        <ConsoleSidebar active={route} onSelect={navigate} />
        <SidebarInset className="min-h-0 min-w-0 overflow-hidden">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
            <div className="mx-auto w-full max-w-5xl px-6 py-6">
              <Page />
            </div>
          </div>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  )
}
