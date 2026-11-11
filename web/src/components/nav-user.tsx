/**
 * 侧栏页脚：模型提供商入口 + 后端连接状态。
 *
 * 这里的上一版是「连接状态下拉菜单」，只有「打开设置 / 重新检测」两项 ——
 * 那个位置是整条侧栏最容易够到的一格，拿来放一个两项目录是浪费。
 * 参考 LobeChat 的做法：页脚是一个**明确的入口 + 一句状态摘要**。
 *
 * 为什么是「模型提供商」而不是「设置」：
 * 这是这个应用里唯一会反复回来的配置（加一个网关、换一个 key、补一次模型清单），
 * 而访问令牌是一次性的、填完就不管了（何况后端没配 API_TOKEN 时它根本不存在）。
 * 入口指向设置抽屉的提供商页（`openSettings("providers")`）。
 *
 * 为什么状态摘要要写「已配置 N 个 / 检测中 / 未连接」：
 * 页脚折叠成图标栏时文字全被隐藏，只留图标，所以按钮本身必须有 tooltip，
 * 而展开态要能一眼看出"配置齐了没、后端通不通"。
 */

import {
  ChevronsUpDownIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  KeyRoundIcon,
  LoaderCircleIcon,
  RefreshCwIcon,
  ServerCrashIcon,
  SettingsIcon,
  TriangleAlertIcon,
} from "lucide-react"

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
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar"
import { useProviders } from "@/features/settings/use-providers"
import { describeHealth, useAppState } from "@/lib/app-state"

/** 提供商配置的一句话摘要。 */
function describeProviders(
  state: ReturnType<typeof useProviders>["state"]
): { label: string; tone: "ok" | "warn" | "pending" } {
  if (state.phase === "loading") {
    return { label: "读取配置", tone: "pending" }
  }
  if (state.phase === "error") {
    return { label: "配置读取失败", tone: "warn" }
  }
  const total = state.data.providers.length
  if (total === 0) {
    // 0 个不是错误：只靠 .env 里的默认厂商也能聊。但值得提一句，
    // 因为「我的网关怎么不出现」通常就是还没配。
    return { label: "仅默认厂商", tone: "pending" }
  }
  return { label: `${total} 个提供商`, tone: "ok" }
}

export function NavUser() {
  const { isMobile } = useSidebar()
  const { health, refreshHealth, openSettings, authRequired } = useAppState()
  const providers = useProviders()
  const status = describeHealth(health)
  const providerStatus = describeProviders(providers.state)

  const StatusIcon =
    status.tone === "ok"
      ? CircleCheckIcon
      : status.tone === "error"
        ? CircleAlertIcon
        : LoaderCircleIcon

  const ProviderIcon =
    providerStatus.tone === "ok"
      ? CircleCheckIcon
      : providerStatus.tone === "warn"
        ? TriangleAlertIcon
        : CircleAlertIcon

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <SidebarMenuButton
              size="lg"
              className="data-[state=open]:bg-sidebar-accent data-[state=open]:text-sidebar-accent-foreground"
              tooltip="模型提供商"
            >
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-sidebar-accent text-sidebar-accent-foreground">
                <SettingsIcon className="size-4" />
              </div>
              <div className="grid flex-1 text-left leading-tight">
                <span className="truncate font-medium text-sm">模型提供商</span>
                <span className="truncate text-xs text-muted-foreground">
                  {providerStatus.label}
                </span>
              </div>
              <ChevronsUpDownIcon className="ml-auto size-4" />
            </SidebarMenuButton>
          </DropdownMenuTrigger>

          <DropdownMenuContent
            className="w-60"
            side={isMobile ? "bottom" : "right"}
            align="end"
            sideOffset={4}
          >
            <DropdownMenuLabel className="flex flex-col gap-0.5">
              <span className="flex items-center gap-1.5 font-medium text-sm">
                <ProviderIcon className="size-3.5" />
                {providerStatus.label}
              </span>
              <span className="truncate font-normal text-muted-foreground text-xs">
                运行期登记的第三方 OpenAI 兼容网关
              </span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={() => {
                openSettings("providers")
              }}
            >
              <SettingsIcon />
              管理提供商
            </DropdownMenuItem>
            {authRequired ? (
              <DropdownMenuItem
                onSelect={() => {
                  openSettings("token")
                }}
              >
                <KeyRoundIcon />
                访问令牌
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="flex flex-col gap-0.5">
              <span className="flex items-center gap-1.5 font-normal text-xs">
                <StatusIcon
                  className={
                    status.tone === "pending" ? "size-3 animate-spin" : "size-3"
                  }
                />
                后端{status.label}
              </span>
            </DropdownMenuLabel>
            <DropdownMenuItem
              disabled={health.phase === "loading"}
              onSelect={() => {
                refreshHealth()
                providers.refresh()
              }}
            >
              {health.phase === "error" ? <ServerCrashIcon /> : <RefreshCwIcon />}
              重新检测
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
