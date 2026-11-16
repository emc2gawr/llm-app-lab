/**
 * 顶栏：侧栏开关 + 当前页面名 + 后端状态 + 全局动作。
 *
 * 高 `h-12`、左 `px-3` 是外壳骨架，不动。布局重做后这里只做两件事：
 *
 * 1. **去掉侧栏开关键的竖分隔线**。导航已经不在侧栏顶部堆五行，开关旁边
 *    紧跟着的标题就是"当前在哪"，中间再插一条竖线只是在两个本来就连着的
 *    东西之间划界线。
 * 2. **健康状态从"图标 + 文字"改成"圆点 + 文字"**：ok 时是一个 `size-1.5`
 *    的 emerald 圆点，异常时才换成红色/转圈的图标。圆点比图标安静 ——
 *    顶栏是 chrome，一切正常时它不该有图形化的东西在发光。
 *
 * 为什么状态在顶栏和侧栏页脚各出现一次：顶栏是主要可见区（侧栏常被折叠成
 * 图标栏，那时页脚只剩一个图标），侧栏页脚是"设置入口"所在。两处共用
 * `describeHealth()`，所以文案不会各说各的。
 */

import {
  CircleAlertIcon,
  KeyRoundIcon,
  LoaderCircleIcon,
  RefreshCwIcon,
} from "lucide-react"

import { ThemeToggle } from "@/components/theme-toggle"
import { Button } from "@/components/ui/button"
import { SidebarTrigger } from "@/components/ui/sidebar"
import { describeHealth, useAppState } from "@/lib/app-state"
import type { TabDef } from "@/lib/tabs"
import { cn } from "cn"

type TopBarProps = {
  tab: TabDef
}

export function TopBar({ tab }: TopBarProps) {
  const { health, refreshHealth, refreshWorkspace, openSettings, authRequired } =
    useAppState()
  const status = describeHealth(health)
  const Icon = tab.icon

  return (
    <header className="flex h-12 shrink-0 items-center gap-2 px-3">
      {/* 窄屏：打开侧栏抽屉；宽屏：折叠成图标栏。同一个按钮，不做两套。 */}
      <SidebarTrigger />

      {/* min-w-0 让长标题在窄屏下被压缩而不是把右侧动作挤出屏幕。
          这里只放标题（相当于 breadcrumb 的当前位置），不放描述 ——
          描述由页面自己承担，两处都写会读起来像复制粘贴。 */}
      <div className="flex min-w-0 items-center gap-1.5">
        <Icon className="size-3.5 shrink-0 text-muted-foreground/70" />
        <span
          className="truncate font-medium text-[13px] tracking-tight"
          title={tab.description}
        >
          {tab.title}
        </span>
      </div>

      <div className="ml-auto flex shrink-0 items-center gap-0.5">
        <span
          className={cn(
            "mr-1 hidden items-center gap-1.5 font-mono text-[11px] sm:flex",
            status.tone === "error"
              ? "text-red-600 dark:text-red-400"
              : "text-muted-foreground"
          )}
          title={status.detail}
        >
          {status.tone === "ok" ? (
            // 一切正常时只留一个圆点：安静的 chrome 不抢内容。
            <span className="size-1.5 shrink-0 rounded-full bg-emerald-500" />
          ) : status.tone === "pending" ? (
            <LoaderCircleIcon className="size-3 shrink-0 animate-spin" />
          ) : (
            <CircleAlertIcon className="size-3 shrink-0" />
          )}
          <span className="max-w-40 truncate">{status.label}</span>
        </span>

        {/* 一次点击要把"靠后端读出来的东西"都对齐：健康检查之外还有工作目录
            （目录可能在会话期间被删掉，chip 上会一直挂着旧状态）。提供商与 MCP
            不在这里刷 —— 它们只在设置弹窗的分区里用，分区自己带重试。 */}
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => {
            refreshHealth()
            refreshWorkspace()
          }}
          disabled={health.phase === "loading"}
          aria-label="重新检测连接"
          title="重新检测连接"
        >
          <RefreshCwIcon />
        </Button>

        <ThemeToggle />

        {/* 只在后端配了 API_TOKEN 时出现：没配时这个按钮指向一个
            填了也不影响任何请求的输入框，是纯噪音。零散配置入口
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
