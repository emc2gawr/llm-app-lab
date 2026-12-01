/**
 * 侧栏页脚的设置入口：一个按钮直接打开设置弹窗（不接收 `onSelectTab`，设置是覆盖层不是页面）。
 * 副标题报「最该处理的那一件事」：后端未连接就报它，否则报提供商数量（0 个报「还没配置模型」）。
 * 窄屏必须先 `setOpenMobile(false)` 再 `openSettings()` —— 侧栏抽屉与弹窗同为 z-50，不收起会叠在一起。
 */

import { SettingsIcon } from "lucide-react"

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar"
import { useProviders } from "@/features/settings/use-providers"
import { describeHealth, useAppState } from "@/lib/app-state"

/** 提供商配置的一句话摘要，给页脚副标题用。 */
function describeProviders(
  state: ReturnType<typeof useProviders>["state"]
): string {
  if (state.phase === "loading") {
    return "读取配置"
  }
  if (state.phase === "error") {
    return "配置读取失败"
  }
  const total = state.data.providers.length
  if (total === 0) {
    // 0 个不是错误，但聊天一定 409：这行就是「最该处理的那一件事」，别让人以为有兜底厂商。
    return "还没配置模型"
  }
  return `${total} 个提供商`
}

export function NavUser() {
  const { setOpenMobile } = useSidebar()
  const { health, openSettings } = useAppState()
  // 只为了页脚那行副标题：多一次 `GET /admin/providers` 换来「配了几个」一眼可见。
  const providers = useProviders()

  const status = describeHealth(health)

  // 副标题报「最该处理的那一件事」：后端没连上时报数量只会让人以为配置丢了。
  const summary =
    status.tone === "error" ? "后端未连接" : describeProviders(providers.state)

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        {/* 与 `app-sidebar.tsx` 的导航行同一套横向内边距（`px-2.5`），图标
            落同一条竖线；纵向是 `py-2` 的两行块，不是 `h-8` 单行。 */}
        <SidebarMenuButton
          size="lg"
          className="h-auto gap-2 rounded-xl p-0 px-2.5 py-2 hover:bg-foreground/[0.04] hover:text-foreground"
          tooltip="设置"
          onClick={() => {
            // 顺序不能反：先收抽屉再开弹窗（两者都是 z-50）。
            setOpenMobile(false)
            openSettings("providers")
          }}
        >
          <SettingsIcon className="size-4 shrink-0" />
          <div className="grid min-w-0 flex-1 text-left leading-tight">
            <span className="truncate font-medium text-[13px]">设置</span>
            <span className="mt-0.5 truncate text-[11px] text-muted-foreground">
              {summary}
            </span>
          </div>
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
