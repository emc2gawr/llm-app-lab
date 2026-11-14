/**
 * 侧栏页脚的设置菜单：**一个入口，三件平级的事**。
 *
 * ## 菜单结构（2026-11 按用户要求重排）
 *
 * ```
 * 后端已连接                ← 顶部：唯一的"系统状态"，不占菜单项的位
 * ─────────────
 * 运行状态      /metrics
 * 模型提供商    仅默认厂商
 * MCP 服务器    未配置
 * ─────────────
 * 重新检测
 * ```
 *
 * 三条硬约束，改之前先读：
 *
 * 1. **「运行状态 / 模型提供商 / MCP 服务器」必须是平级的三个菜单项**。
 *    它们原来是「导航项 + 底部状态 + 藏在设置抽屉里」三套不同入口，用户要翻
 *    三个地方才能看清系统的三件事。现在同一个菜单里并排，都是 `DropdownMenuItem`。
 * 2. **「打开设置」不单独存在**。它原来是个跳到设置抽屉的菜单项，但抽屉里
 *    就那两个页签，直接点「模型提供商」「MCP 服务器」比「先打开设置再选页签」
 *    少一步。抽屉本身仍然可以通过别的入口打开（401 提示、任务档等）。
 * 3. **不显示「未设置工作目录」**。工作目录决定模型能读哪些文件，它的入口在
 *    输入框左下角、只在任务档出现；在设置菜单里报它的状态属于"提醒了一件
 *    这里改不了的事"。它的摘要逻辑已整个删掉，不要加回来。
 *
 * ## 为什么后端状态放最上面而不是菜单项
 *
 * 它不是一个"可以点进去的页面"，而是其他三项的前提：后端没连上时，
 * 提供商数量、MCP 数量、运行指标全都读不到。放在顶部当状态行，读起来是
 * "前提 + 三件事"，而不是四个并列的入口里最上面的又一个入口。
 *
 * 页脚折叠成图标栏时文字全被隐藏，所以按钮本身必须有 tooltip（`tooltip` 属性）。
 */

import {
  ActivityIcon,
  ChevronsUpDownIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  KeyRoundIcon,
  LayersIcon,
  LoaderCircleIcon,
  PlugIcon,
  RefreshCwIcon,
  ServerCrashIcon,
  SettingsIcon,
} from "lucide-react"
import { useState } from "react"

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
import { useMcpServers } from "@/features/settings/use-mcp-servers"
import { useProviders } from "@/features/settings/use-providers"
import { describeHealth, useAppState } from "@/lib/app-state"
import type { TabId } from "@/lib/tabs"

type Tone = "ok" | "warn" | "pending" | "error"

/** 提供商配置的一句话摘要。 */
function describeProviders(
  state: ReturnType<typeof useProviders>["state"]
): { label: string; tone: Tone } {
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

/** MCP 服务器的一句话摘要。 */
function describeMcp(
  state: ReturnType<typeof useMcpServers>["state"]
): { label: string; tone: Tone } {
  if (state.phase === "loading") {
    return { label: "读取配置", tone: "pending" }
  }
  if (state.phase === "error") {
    return { label: "配置读取失败", tone: "warn" }
  }
  const total = state.data.servers.length
  const enabled = state.data.servers.filter((server) => server.enabled).length
  if (total === 0) {
    return { label: "未配置", tone: "pending" }
  }
  if (enabled === 0) {
    return { label: `${total} 个 · 全停用`, tone: "warn" }
  }
  return { label: `${enabled}/${total} 启用`, tone: "ok" }
}

/**
 * 状态图标：ok 打勾、失败告警、其余转圈。
 *
 * 直接渲染成元素，不返回组件类型 —— 后者会让 `react/static-components`
 * 认为这是运行期构造的组件（它无法证明返回的是稳定引用）。
 */
function ToneIcon({ tone, className }: { tone: Tone; className?: string }) {
  if (tone === "ok") {
    return <CircleCheckIcon className={className} />
  }
  if (tone === "warn" || tone === "error") {
    return <CircleAlertIcon className={className} />
  }
  return <LoaderCircleIcon className={className} />
}

type NavUserProps = {
  /** 点「运行状态」时切页。不传就只保留配置相关的项。 */
  onSelectTab?: (tab: TabId) => void
}

export function NavUser({ onSelectTab }: NavUserProps) {
  const { isMobile } = useSidebar()
  const {
    health,
    refreshHealth,
    openSettings,
    authRequired,
    refreshWorkspace,
  } = useAppState()
  const providers = useProviders()
  // 菜单没展开就不拉 MCP 列表：这个组件常驻侧栏，无条件请求会让每次进页面
  // 都多发一个 `GET /admin/mcp-servers`，而绝大多数会话里没人打开这个菜单。
  const [menuOpen, setMenuOpen] = useState(false)
  const mcp = useMcpServers({ enabled: menuOpen })

  const status = describeHealth(health)
  const providerStatus = describeProviders(providers.state)
  const mcpStatus = describeMcp(mcp.state)

  // 页脚那行副标题报「最该处理的那一件事」，不是固定显示提供商数量。
  //
  // **工作目录刻意不参与**：它的入口在任务档输入框左下角，在设置菜单里报
  // 「未设置工作目录」等于提醒一件这里改不了的事（用户已明确要求不显示）。
  const summary =
    status.tone === "error" ? "后端未连接" : providerStatus.label

  // 三个菜单项的**左列图标必须表示"这是哪一件事"，不是"它现在什么状态"**。
  //
  // 之前的写法让它们跟着状态变（ok 打勾、pending 转圈），结果是「模型提供商 /
  // MCP 服务器」两个图标长得一模一样、而且没配置时是个转圈动画 —— 看起来像
  // 还在加载，实际是"没有记录"。状态改由右侧那列文字承担，左列固定用身份图标。
  //
  // 图标直接写在 JSX 里（`<LayersIcon />` / `<PlugIcon />`），不赋给变量再渲染：
  // 赋给变量会让 `react/static-components` 认为这是运行期构造的组件。

  // 「重新检测」要三份数据一起重拉：用户点它时想的是「整个界面刷新一下」，
  // 只重探 /healthz 会让侧栏说"已连接"而提供商仍显示旧的失败。
  // `refreshWorkspace()` 一起刷新，避免任务档左下角还挂着上一次的失效目录。

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
          <DropdownMenuTrigger asChild>
            {/* 与 `app-sidebar.tsx` 的导航行同一套横向内边距（`px-2.5`），
                图标落同一条竖线；纵向是 `py-2` 的两行块，不是 `h-8` 单行。 */}
            <SidebarMenuButton
              size="lg"
              className="h-auto gap-2 rounded-xl p-0 px-2.5 py-2 hover:bg-foreground/[0.04] hover:text-foreground data-[state=open]:bg-foreground/[0.06] data-[state=open]:text-foreground"
              tooltip="设置"
            >
              <SettingsIcon className="size-4 shrink-0" />
              <div className="grid min-w-0 flex-1 text-left leading-tight">
                <span className="truncate font-medium text-[13px]">设置</span>
                <span className="mt-0.5 truncate text-[11px] text-muted-foreground">
                  {summary}
                </span>
              </div>
              <ChevronsUpDownIcon className="ml-auto size-3.5 shrink-0 text-muted-foreground/60" />
            </SidebarMenuButton>
          </DropdownMenuTrigger>

          <DropdownMenuContent
            className="w-64"
            side={isMobile ? "bottom" : "right"}
            align="end"
            sideOffset={4}
          >
            {/* 顶部：系统状态。不是可点入口，所以用 Label 而不是 Item。
                第二行给出版本号 / 失败原因，排障时不用再去别处找。 */}
            <DropdownMenuLabel className="flex flex-col gap-0.5">
              <span className="flex items-center gap-1.5 font-medium text-[13px]">
                <ToneIcon
                  className={
                    status.tone === "pending"
                      ? "size-3.5 animate-spin"
                      : "size-3.5"
                  }
                  tone={status.tone}
                />
                后端{status.label}
              </span>
              <span className="truncate font-normal text-[11px] text-muted-foreground leading-relaxed">
                {status.detail}
              </span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />

            {/* 三件平级的事。顺序按「看得频次 × 改的频次」排：运行状态看最多，
                MCP 改最少，所以它在最后。 */}
            {onSelectTab ? (
              <DropdownMenuItem
                onSelect={() => {
                  onSelectTab("ops")
                }}
              >
                <ActivityIcon />
                <span className="flex-1">运行状态</span>
                <span className="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
                  /metrics
                </span>
              </DropdownMenuItem>
            ) : null}

            <DropdownMenuItem
              onSelect={() => {
                openSettings("providers")
              }}
            >
              <LayersIcon />
              <span className="flex-1">模型提供商</span>
              <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">
                {providerStatus.label}
              </span>
            </DropdownMenuItem>

            <DropdownMenuItem
              onSelect={() => {
                openSettings("mcp")
              }}
            >
              <PlugIcon />
              <span className="flex-1">MCP 服务器</span>
              <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">
                {mcpStatus.label}
              </span>
            </DropdownMenuItem>

            {authRequired ? (
              <DropdownMenuItem
                onSelect={() => {
                  openSettings("token")
                }}
              >
                <KeyRoundIcon />
                <span className="flex-1">访问令牌</span>
              </DropdownMenuItem>
            ) : null}

            <DropdownMenuSeparator />
            <DropdownMenuItem
              disabled={health.phase === "loading"}
              onSelect={() => {
                refreshHealth()
                providers.refresh()
                mcp.refresh()
                refreshWorkspace()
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
