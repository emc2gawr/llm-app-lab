/**
 * 窄屏（<768px）底部固定导航条：侧栏在窄屏是覆盖式抽屉，收起后页面上没有任何导航入口。
 * 不是 `fixed bottom-0` 浮层（会盖住内容底部，得给每页补底部 padding，忘一处就是事故），
 * 而是 `SidebarInset` 里最后一个 flex 子项，自己占 56px，内容区自动缩到它上面。
 */

import { SettingsIcon } from "lucide-react"

import { describeHealth, useAppState } from "@/lib/app-state"
import { TABS, type TabId } from "@/lib/tabs"
import { cn } from "cn"

type MobileTabBarProps = {
  activeTab: TabId
  onSelectTab: (tab: TabId) => void
}

export function MobileTabBar({ activeTab, onSelectTab }: MobileTabBarProps) {
  const { openSettings, health } = useAppState()
  const status = describeHealth(health)

  return (
    <nav
      aria-label="页面导航"
      className="flex h-14 shrink-0 items-stretch border-border/60 border-t bg-background md:hidden"
    >
      {TABS.map((tab) => {
        const Icon = tab.icon
        const active = tab.id === activeTab
        return (
          <button
            key={tab.id}
            type="button"
            onClick={() => {
              onSelectTab(tab.id)
            }}
            aria-current={active ? "page" : undefined}
            title={tab.description}
            className={cn(
              "flex min-w-0 flex-1 flex-col items-center justify-center gap-1 text-[11px] transition-colors duration-200 motion-reduce:transition-none",
              active
                ? "text-foreground"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Icon className="size-5 shrink-0" />
            <span className="max-w-full truncate px-0.5">{tab.title}</span>
          </button>
        )
      })}

      <button
        type="button"
        onClick={() => {
          openSettings("providers")
        }}
        title={`设置 · ${status.label}`}
        className="flex min-w-0 flex-1 flex-col items-center justify-center gap-1 text-[11px] text-muted-foreground transition-colors duration-200 hover:text-foreground motion-reduce:transition-none"
      >
        <SettingsIcon className="size-5 shrink-0" />
        <span className="max-w-full truncate px-0.5">设置</span>
      </button>
    </nav>
  )
}
