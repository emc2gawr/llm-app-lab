/**
 * 侧栏页脚的设置入口：**一个按钮，点一下直接打开设置弹窗**。
 *
 * ## 2026-11-16（第二轮）：下拉菜单整个删掉
 *
 * 原来点这里是展开一个 `DropdownMenu`：顶部一行后端状态，中间五个分区入口
 * （模型提供商 / 向量与精排 / MCP 服务器 / 使用量与账单 / 访问令牌），底部
 * 一条「重新检测」。现在点一下直接落在弹窗的「模型提供商」分区。理由：
 *
 * 1. **菜单里每一项在弹窗左栏都有**，中间这层等于把同一个选择做了两遍，
 *    还要求用户先认出「我要的那件事在菜单第几行」。
 * 2. **菜单会糊住内容**：它是侧栏最底下一行往上弹的，展开高度正好盖住对话
 *    输入框左下角那块（工作目录 chip 就在那儿）。
 * 3. 「重新检测」在顶栏本来就有（`top-bar.tsx` 的 `RefreshCwIcon`），而且
 *    那里还常显状态圆点，比菜单顶部那行状态更容易看见 —— 删掉不损失能力。
 *
 * 所以本组件只剩两件事：一个按钮 + 一行副标题。副标题报「最该处理的那一件
 * 事」：后端没连上就报「后端未连接」，否则报提供商数量（0 个报「还没配置模型」）。
 *
 * ## 三条不能再退回去的约束
 *
 * 1. **不接收 `onSelectTab`**。设置弹窗是覆盖层，不是页面，不存在"切到设置
 *    页"这件事；所有入口都叫 `openSettings(tab)`，与 `TopBar`、`MobileTabBar`、
 *    401 提示一致。
 * 2. **不显示「未设置工作目录」**。工作目录决定模型能读哪些文件，入口在输入框
 *    左下角、只在任务档出现；在这里提醒一件改不了的事只是噪音。
 * 3. **窄屏必须先收起侧栏抽屉**：`setOpenMobile(false)` 要在 `openSettings()`
 *    之前调用。窄屏的侧栏本身就是 `SidebarProvider` 里那个 `Sheet`（同样是
 *    `z-50`），不收起的话它和后打开的弹窗会叠在一起。
 *
 * 页脚折叠成图标栏时文字全被隐藏，所以按钮本身必须有 tooltip（`tooltip` 属性）。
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
    // 0 个不是错误（服务能起、页面能开），但聊天一定会 409 —— 所以这行
    // 就是「最该处理的那一件事」，写清「还没配」，别让人以为有兜底厂商。
    return "还没配置模型"
  }
  return `${total} 个提供商`
}

export function NavUser() {
  const { setOpenMobile } = useSidebar()
  const { health, openSettings } = useAppState()
  // 只为了页脚那行副标题。多一次 `GET /admin/providers` 换来的是"配了几个
  // 提供商"这个一眼可见的事实 —— 用户配完网关回来看不到任何变化，
  // 会怀疑是不是没保存上。
  const providers = useProviders()

  const status = describeHealth(health)

  // 页脚那行副标题报「最该处理的那一件事」，不是固定显示提供商数量。
  // 后端没连上时提供商数量根本读不出来，报它只会让人以为是配置丢了。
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
            // 顺序不能反：先收抽屉再开弹窗（见头注释第 3 条）。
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
