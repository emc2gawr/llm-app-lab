/**
 * 设置弹窗 —— 居中大弹窗 + 左侧分类导航 + 右侧分节内容。
 *
 * ## 为什么从「右侧抽屉 + 顶部 tabs」换成这个
 *
 * 原来的抽屉只能塞三页，且顶部 tabs 是**平铺**的：再加「向量与精排」「使用量与
 * 账单」就变成五个等宽药丸，扫读成本比分类导航高。分类导航的每一项还能带一句
 * 右侧状态（「1 个」「未配置」），抽屉里的 tabs 做不到。
 *
 * ## 为什么不新建 `ui/dialog.tsx`
 *
 * `web/DESIGN.md` §8 把 `web/src/components/ui/*.tsx` 锁在 33 个 —— 新建就是
 * 第 34 个。而 `sheet.tsx` 本身就是 `radix-ui` 的 `Dialog` 封装，居中只是
 * 另一组定位类，所以给 `side` 加了个 `"center"` 取值。全站仍然只有一套
 * Dialog 实现，焦点捕获 / Esc / `aria-modal` 不用写第二遍。
 *
 * ## 交互纪律（抄 unsloth 的三处，都是实测踩出来的）
 *
 * 1. **打开时焦点落在当前分区**，而不是弹窗里第一个可聚焦元素（那个通常是
 *    关闭键，用户 Tab 一下就跑出弹窗了）。
 * 2. **切换分区后焦点跟着走**：键盘用户按 Tab 在 rail 里移动，选中项必须
 *    可见 —— 分区多到需要滚动时，不 `scrollIntoView` 就会「焦点在屏幕外」。
 * 3. **关闭后焦点回到打开它的那个按钮**：Radix 默认会还给 `DialogTrigger`，
 *    但设置弹窗是**程序化打开**的（`openSettings("providers")`），没有 trigger，
 *    所以自己记 opener。
 *
 * ## 为什么内容区自己滚、rail 自己滚
 *
 * 外层 `overflow-hidden` + 网格 `grid-rows-[auto_minmax(0,1fr)]`，两栏各自
 * `overflow-y-auto`。这样 rail 长了不会把内容区顶下去，内容区长了也不会
 * 把 rail 的标题卷走。
 */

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

/**
 * 分组而不是平铺：五个分区平铺时「哪几个是一件事」全靠标题猜，
 * 分组之后「模型与检索 / 运行时 / 访问」这三组语义自明。
 */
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

/**
 * 「更多」分区单独拆一个 chunk。
 *
 * 理由（R2）：这一页只有两个按钮和一段只读信息，但它要知道控制台地址、会引
 * `toast`/`clipboard` —— 对绝大多数「打开设置改个模型」的用户来说永远用不到。
 * 懒加载让主 bundle 的增量接近 0（实测见验收记录），代价是第一次点「更多」时
 * 有一次几毫秒的模块加载。
 */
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

  // 打开时把焦点送到当前分区；能送到就阻止 Radix 的默认首焦点。
  //
  // 顺带在这里记 opener：设置弹窗是**受控**的（`open={settingsOpen}`），
  // 由 `openSettings(tab)` 直接 setState 打开，`onOpenChange(true)` 根本不会
  // 触发 —— 早前把捕获写在那儿，`openerRef` 永远是 null，关闭后焦点只能落到
  // `BODY`。而 Radix 的 `onOpenAutoFocus` 是「即将把焦点搬进弹窗」的那一刻，
  // 此刻 `document.activeElement` 还是触发它的那个元素，是唯一可靠的捕获点。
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
      // 只在焦点还在 rail 里（或已经丢了）时才抢焦点：
      // 用户点完左侧分区后接着去右边操作，不该被拽回来。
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

  // 关掉动画结束后把自己清空，避免下次打开闪一下旧内容。
  // （不在这里做，Radix 卸载子树时自然清空。）

  function handleOpenChange(open: boolean) {
    // 打开那条分支实际上走不到（见 handleOpenAutoFocus 的说明），
    // 但留着：万一将来有人给这里加 DialogTrigger，语义仍然对。
    setSettingsOpen(open)
  }

  /**
   * 关闭后把焦点还给打开它的那个元素。
   *
   * 为什么不能放在 `handleOpenChange(false)` 里用 `requestAnimationFrame`：
   * Radix Dialog 在**退场动画结束后**才触发 `onCloseAutoFocus`，它晚于
   * `onOpenChange(false)` 那一帧 —— 那次 rAF 先把焦点还回去，Radix 随后按
   * 默认行为去找 DialogTrigger（本仓没有）并清空焦点，结果落到 `BODY`。
   * 实测就是这个时序，所以改成在这里接管并 `preventDefault()`。
   */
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
                  /* 窄屏用 contents 让分组盒子消失：四颗 tab 要排成一条平坦的流，
                     否则分组各自 flex-col 会排成多列，而人读横排是行优先的 ——
                     分组被打乱看起来像跳行。宽屏才恢复纵向分组。 */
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
