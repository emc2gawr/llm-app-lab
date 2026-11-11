/**
 * 顶栏：侧栏折叠按钮 + 当前页面名 + 后端状态 + 全局动作。
 *
 * 为什么状态在顶栏和侧栏页脚各出现一次：顶栏是主要可见区（侧栏常被折叠成
 * 图标栏，那时页脚只剩一个图标），侧栏页脚是"设置入口"所在。两处共用
 * `describeHealth()`，所以文案不会各说各的。
 */

import {
  CircleAlertIcon,
  CircleCheckIcon,
  KeyRoundIcon,
  LoaderCircleIcon,
  RefreshCwIcon,
} from "lucide-react"

import { ThemeToggle } from "@/components/theme-toggle"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { SidebarTrigger } from "@/components/ui/sidebar"
import { describeHealth, useAppState } from "@/lib/app-state"
import type { TabDef } from "@/lib/tabs"
import { cn } from "cn"

type TopBarProps = {
  tab: TabDef
}

export function TopBar({ tab }: TopBarProps) {
  const { health, refreshHealth, openSettings, authRequired } = useAppState()
  const status = describeHealth(health)
  const Icon = tab.icon

  const StatusIcon =
    status.tone === "ok"
      ? CircleCheckIcon
      : status.tone === "error"
        ? CircleAlertIcon
        : LoaderCircleIcon

  return (
    <header className="sticky top-0 z-10 flex h-12 shrink-0 items-center gap-2 border-b bg-background px-3">
      <SidebarTrigger />

      <Separator orientation="vertical" className="h-4" />

      {/* min-w-0 让长标题在窄屏下被压缩而不是把右侧动作挤出屏幕。
          这里只放标题（相当于 breadcrumb 的当前位置），不放描述 ——
          描述由页面自己的 PageHeader 承担，两处都写会读起来像复制粘贴。 */}
      <div className="flex min-w-0 items-center gap-2">
        <Icon className="size-4 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium text-sm" title={tab.description}>
          {tab.title}
        </span>
      </div>

      <div className="ml-auto flex shrink-0 items-center gap-1">
        <span
          className={cn(
            "hidden items-center gap-1.5 text-xs md:flex",
            status.tone === "error" && "text-destructive",
            status.tone !== "error" && "text-muted-foreground"
          )}
          title={status.detail}
        >
          <StatusIcon
            className={cn("size-3.5", status.tone === "pending" && "animate-spin")}
          />
          <span className="max-w-40 truncate">{status.label}</span>
        </span>

        <Separator orientation="vertical" className="mx-1 hidden h-4 md:block" />

        <Button
          variant="ghost"
          size="icon-sm"
          onClick={refreshHealth}
          disabled={health.phase === "loading"}
          aria-label="重新检测连接"
          title="重新检测连接"
        >
          <RefreshCwIcon />
        </Button>

        <ThemeToggle />

        {/* 只在后端配了 API_TOKEN 时出现：没配时这个按钮指向一个
            填了也不影响任何请求的输入框，是纯噪音。零散的配置入口
            统一在左下角，这里不重复。 */}
        {authRequired ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              openSettings("token")
            }}
            aria-label="访问令牌"
            title="访问令牌"
          >
            <KeyRoundIcon />
            <span className="hidden sm:inline">令牌</span>
          </Button>
        ) : null}
      </div>
    </header>
  )
}
