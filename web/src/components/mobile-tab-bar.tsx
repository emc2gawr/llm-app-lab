/**
 * 窄屏（<768px）底部固定导航条。
 *
 * 宽屏的页面导航在侧栏里，窄屏侧栏变成覆盖式抽屉 —— 抽屉收起时页面上
 * 没有任何导航入口，只能靠顶栏那个开关把抽屉再拉出来，"换个页面"变成
 * 两次点击加一次全屏遮挡。所以窄屏单独给一条底部 tab bar：页面切换是
 * 一等动作，它该一直可见。
 *
 * 为什么是这一层而不是做成 `fixed bottom-0` 的浮层：
 * 浮层会盖住内容底部（对话页的输入框、知识库表格最后一行），必须给每个
 * 页面补一个"底部安全距离"的 padding，而任何一处忘了补就是一次真事故。
 * 这里是 `SidebarInset` 里的最后一个 flex 子项，自己占 56px 高度，内容区
 * 自动缩到它上面 —— 不需要任何页面知道它存在。
 *
 * 为什么是「`TABS` 全部 + 设置」：
 * 页面是一个闭合集合（`TABS`），少一项就等于那一页在窄屏不可达。设置虽然
 * 是弹窗不是页面，但它是唯一"配了才能用"的入口，塞进侧栏抽屉意味着窄屏
 * 用户要先想起"设置在哪"再点两次。直接给一个位置更省事。
 *
 * 2026-11-16：「运行状态」页删掉之后这里从 6 项变 5 项（4 页 + 设置）。
 * 上方那句「5 个页面 + 设置共 6 项」的数字不再写死 —— 数字是 `TABS` 的长度，
 * 再抄一次只会又多一处会过期的地方。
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
