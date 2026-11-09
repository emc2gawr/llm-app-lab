/**
 * 侧栏页脚：后端连接状态 + Token 入口。
 *
 * 模板里的这个位置是"shadcn / m@example.com / Upgrade to Pro"的假用户菜单。
 * 这个应用没有账号体系，只有一个共享的 API token，所以这里换成真实信息：
 * 后端通不通、指向哪个版本、以及去哪填 token。
 *
 * 状态用「图标 + 文字」而不是纯色圆点：这套主题是纯 neutral 的，
 * 没有 success/warning 色板，只靠颜色既不够区分也过不了无障碍检查。
 */

import {
  ChevronsUpDownIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  KeyRoundIcon,
  LoaderCircleIcon,
  RefreshCwIcon,
  ServerCrashIcon,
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
import { describeHealth, useAppState } from "@/lib/app-state"

export function NavUser() {
  const { isMobile } = useSidebar()
  const { health, refreshHealth, setTokenSheetOpen, token } = useAppState()
  const status = describeHealth(health)

  const StatusIcon =
    status.tone === "ok"
      ? CircleCheckIcon
      : status.tone === "error"
        ? CircleAlertIcon
        : LoaderCircleIcon

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <SidebarMenuButton
              size="lg"
              className="data-[state=open]:bg-sidebar-accent data-[state=open]:text-sidebar-accent-foreground"
              tooltip="连接状态"
            >
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-sidebar-accent text-sidebar-accent-foreground">
                <StatusIcon
                  className={
                    status.tone === "pending"
                      ? "size-4 animate-spin"
                      : "size-4"
                  }
                />
              </div>
              <div className="grid flex-1 text-left leading-tight">
                <span className="truncate font-medium text-sm">
                  {status.label}
                </span>
                <span className="truncate text-xs text-muted-foreground">
                  {token ? "令牌已配置" : "令牌未配置"}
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
              <span className="font-medium text-sm">{status.label}</span>
              <span className="truncate font-normal text-muted-foreground text-xs">
                {status.detail}
              </span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={() => {
                setTokenSheetOpen(true)
              }}
            >
              <KeyRoundIcon />
              {token ? "修改令牌" : "填写令牌"}
            </DropdownMenuItem>
            <DropdownMenuItem
              disabled={health.phase === "loading"}
              onSelect={() => {
                refreshHealth()
              }}
            >
              {health.phase === "error" ? (
                <ServerCrashIcon />
              ) : (
                <RefreshCwIcon />
              )}
              重新检测
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
