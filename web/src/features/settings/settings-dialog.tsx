/** 设置弹窗：居中大弹窗 + 左侧分类导航 + 右侧分节内容；打开落焦当前分区、切分区跟着走、关闭还给程序化打开它的按钮（没有 DialogTrigger）。 */

import { lazy, Suspense, useEffect, useRef } from "react"
import {
  CableIcon,
  KeyRoundIcon,
  LayersIcon,
  LayoutGridIcon,
  type LucideIcon,
  SlidersHorizontalIcon,
  WalletIcon,
  XIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet"
import { McpServersSection } from "@/features/settings/mcp-servers-section"
import { ProvidersSection } from "@/features/settings/providers-section"
import { RagSection } from "@/features/settings/rag-section"
import { TokenSection } from "@/features/settings/token-section"
import { UsageSection } from "@/features/usage/usage-section"
import { useAppState, type SettingsTab } from "@/lib/app-state"
import { cn } from "cn"

type NavItem = {
  id: SettingsTab
  label: string
  icon: LucideIcon
  /** 只在后端启用鉴权时出现的分区。 */
  requiresAuth?: boolean
}

/** 分组而不是平铺：模型与检索 / 运行时 / 访问三组语义自明。 */
const NAV_GROUPS: Array<{ id: string; label: string; items: NavItem[] }> = [
  {
    id: "models",
    label: "模型与检索",
    items: [
      { id: "providers", label: "模型提供商", icon: LayersIcon },
      { id: "rag", label: "向量与精排", icon: SlidersHorizontalIcon },
    ],
  },
  {
    id: "runtime",
    label: "运行时",
    items: [
      { id: "mcp", label: "MCP 服务器", icon: CableIcon },
      { id: "usage", label: "使用量与账单", icon: WalletIcon },
    ],
  },
  {
    id: "access",
    label: "访问",
    items: [
      { id: "token", label: "访问令牌", icon: KeyRoundIcon, requiresAuth: true },
    ],
  },
  {
    id: "other",
    label: "其他",
    // 不带 requiresAuth：控制台在没开鉴权时也能进（令牌门自己会判断）。
    items: [{ id: "more", label: "更多", icon: LayoutGridIcon }],
  },
]

/** rail 里每个分区按钮都带这个属性，焦点管理靠它找元素。 */
const TAB_ATTR = "data-settings-tab"

/** 「更多」分区懒加载（R2）；这一页要知道控制台地址并引 toast/clipboard，多数用户用不到。 */
const MoreSection = lazy(async () => {
  const module = await import("./more-section")
  return { default: module.MoreSection }
})

export function SettingsDialog() {
  const { settingsOpen, setSettingsOpen, settingsTab, setSettingsTab, authRequired } =
    useAppState()

  const railRef = useRef<HTMLDivElement | null>(null)
  const contentRef = useRef<HTMLDivElement | null>(null)
  // 打开设置的那个元素。设置弹窗是程序化打开的，没有 DialogTrigger 可回退。
  const openerRef = useRef<HTMLElement | null>(null)

  const visibleGroups = NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => !item.requiresAuth || authRequired),
  })).filter((group) => group.items.length > 0)

  const visibleTabs = visibleGroups.flatMap((group) => group.items)

  // 选中态兜底：分区被隐藏（后端不要令牌）时落到第一个可见分区。
  const activeTab: SettingsTab =
    visibleTabs.find((item) => item.id === settingsTab)?.id ??
    visibleTabs[0]?.id ??
    "providers"

  /** 让 rail 里某个分区按钮获得焦点并进入可视区。 */
  function focusTab(id: SettingsTab) {
    const rail = railRef.current
    if (!rail) {
      return false
    }
    const button = rail.querySelector<HTMLButtonElement>(`[${TAB_ATTR}="${id}"]`)
    if (!button) {
      return false
    }
    button.focus({ preventScroll: true })
    button.scrollIntoView({ block: "nearest", inline: "nearest" })
    return true
  }

  // 打开时把焦点送到当前分区并记下 opener：弹窗是受控的，`onOpenChange(true)` 不会触发；`onOpenAutoFocus` 此刻 `document.activeElement` 仍是触发元素，是唯一可靠的捕获点。
  function handleOpenAutoFocus(event: Event) {
    openerRef.current = document.activeElement as HTMLElement | null
    if (focusTab(activeTab)) {
      event.preventDefault()
    }
  }

  // 切换分区后焦点跟着走（键盘用户在 rail 里按方向键时必需）。
  useEffect(() => {
    if (!settingsOpen) {
      return
    }
    const frame = requestAnimationFrame(() => {
      const rail = railRef.current
      if (!rail) {
        return
      }
      const button = rail.querySelector<HTMLButtonElement>(
        `[${TAB_ATTR}="${activeTab}"]`
      )
      // 只在焦点还在 rail 里（或已丢失）时才抢焦点，不打断点完分区去右边操作的用户。
      const focusInRail = !document.activeElement || rail.contains(document.activeElement)
      if (button && focusInRail && document.activeElement !== button) {
        button.focus({ preventScroll: true })
        button.scrollIntoView({ block: "nearest", inline: "nearest" })
      }
    })
    return () => cancelAnimationFrame(frame)
  }, [settingsOpen, activeTab])

  // 切换分区时内容区回到顶部，否则从长页切到短页会停在半空。
  useEffect(() => {
    if (settingsOpen) {
      contentRef.current?.scrollTo({ top: 0 })
    }
  }, [settingsOpen, activeTab])


  function handleOpenChange(open: boolean) {
    // 打开那条分支实际走不到（见 handleOpenAutoFocus 的说明），留着以防将来加 DialogTrigger。
    setSettingsOpen(open)
  }

  /** 关闭后把焦点还给 opener：不能早一帧，Radix 在退场动画结束后才触发 `onCloseAutoFocus`，早了会被它清空落到 `BODY`，所以在这里接管并 `preventDefault()`。 */
  function handleCloseAutoFocus(event: Event) {
    const opener = openerRef.current
    event.preventDefault()
    if (opener?.isConnected) {
      opener.focus({ preventScroll: true })
    }
  }

  return (
    <Sheet open={settingsOpen} onOpenChange={handleOpenChange}>
      <SheetContent
        side="center"
        showCloseButton={false}
        aria-describedby={undefined}
        onOpenAutoFocus={handleOpenAutoFocus}
        onCloseAutoFocus={handleCloseAutoFocus}
        className="p-0"
      >
        <div className="grid h-full min-h-0 grid-cols-1 grid-rows-[auto_minmax(0,1fr)] md:grid-cols-[13rem_minmax(0,1fr)]">
          {/* ---------------------------------------------------------- rail */}
          <div className="flex min-h-0 min-w-0 flex-col border-border/60 border-b md:border-r md:border-b-0">
            <div className="flex items-center gap-2 px-3 pt-3.5 pb-2 md:pt-4">
              <SheetTitle className="font-medium text-[15px] tracking-tight">
                设置
              </SheetTitle>
              {/* 关闭键在 rail 里而不是右上角：居中弹窗的右上角离内容区太远，
                  而且 rail 在窄屏会变成顶部横条，放这里两种布局都在同一位。 */}
              <Button
                variant="ghost"
                size="icon-sm"
                className="ml-auto shrink-0"
                onClick={() => handleOpenChange(false)}
              >
                <XIcon />
                <span className="sr-only">关闭设置</span>
              </Button>
            </div>

            <div
              ref={railRef}
              className="flex min-h-0 flex-1 flex-wrap gap-1 px-2 pb-2 md:flex-col md:flex-nowrap md:overflow-x-visible md:overflow-y-auto"
              role="tablist"
              aria-orientation="vertical"
              aria-label="设置分区"
            >
              {visibleGroups.map((group) => (
                <div
                  key={group.id}
                  className="contents md:flex md:shrink-0 md:flex-col md:gap-1 md:not-first:mt-3"
                >
                  {/* 分组标题在窄屏隐藏：横向条带里塞不下，且分区名自己够清楚。 */}
                  <p className="hidden px-2.5 text-[11px] text-muted-foreground md:block">
                    {group.label}
                  </p>
                  {group.items.map((item) => {
                    const Icon = item.icon
                    const selected = item.id === activeTab
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="tab"
                        aria-selected={selected}
                        {...{ [TAB_ATTR]: item.id }}
                        onClick={() => {
                          setSettingsTab(item.id)
                          contentRef.current?.scrollTo({ top: 0 })
                        }}
                        className={cn(
                          "flex h-8 shrink-0 items-center gap-2 rounded-full px-2.5 text-left text-[13px] transition-colors duration-200 motion-reduce:transition-none",
                          selected
                            ? "bg-foreground/[0.06] text-foreground"
                            : "text-muted-foreground hover:bg-foreground/[0.04] hover:text-foreground dark:hover:bg-foreground/[0.06]"
                        )}
                      >
                        <Icon className="size-4 shrink-0" />
                        <span className="truncate">{item.label}</span>
                      </button>
                    )
                  })}
                </div>
              ))}
            </div>
          </div>

          {/* ------------------------------------------------------- content */}
          <div
            ref={contentRef}
            className="min-h-0 min-w-0 overflow-y-auto px-5 pt-4 pb-6 md:px-6"
          >
            {/* 读屏用的当前分区标题：视觉上由各分区自己的 PageHeader 承担。 */}
            <p className="sr-only">{visibleTabs.find((i) => i.id === activeTab)?.label}</p>

            {activeTab === "providers" ? <ProvidersSection /> : null}
            {activeTab === "rag" ? <RagSection /> : null}
            {activeTab === "mcp" ? <McpServersSection /> : null}
            {activeTab === "usage" ? <UsageSection /> : null}
            {activeTab === "token" && authRequired ? <TokenSection /> : null}
            {activeTab === "more" ? (
              <Suspense
                fallback={
                  <p className="text-muted-foreground text-xs">加载中…</p>
                }
              >
                <MoreSection />
              </Suspense>
            ) : null}

            {/* Radix 要求 Dialog 有可读的 Description；我们把这个字段省了
                （`aria-describedby={undefined}`），但留一行给读屏的上下文。 */}
            <SheetDescription className="sr-only">
              设置分区与当前配置。所有改动即时生效，不需要重启服务，除非该分区另有说明。
            </SheetDescription>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}
