/**
 * 侧栏页脚：**一个设置入口 + 一句最该看的摘要**。
 *
 * 这里的上一版是「模型提供商入口」——那时设置抽屉只有令牌和提供商两页，而
 * 令牌页在后端没配 `API_TOKEN` 时根本不存在，所以「提供商」确实是唯一常来的
 * 配置。W8 加了**工作目录**之后这个前提没了：它是三页里唯一「不配就用不了某项
 * 能力」的（不配 → 三个文件工具压根不注册），比提供商更像用户会回来找的东西。
 *
 * 于是入口退成中性的「设置」，**摘要行改为报告最该处理的那一件事**，而不是
 * 固定显示提供商数量：
 *
 * | 状况 | 摘要 | 为什么它优先 |
 * |---|---|---|
 * | 后端未连接 | 后端未连接 | 别的状态都是它推出来的，先修它 |
 * | 工作目录失效 | 工作目录失效 | 用户配过、现在不在了；不说他会以为没配过 |
 * | 工作目录未设置 | 未设置工作目录 | 少一项能力，值得提一句但不算错 |
 * | 其他 | N 个提供商 | 一切正常时展示最常变的东西 |
 *
 * 为什么摘要不显示「令牌」：令牌是一次性的，填完就不再关心；而且后端没要求时
 * 那一页不存在。把它放在菜单里（且只在需要时出现）就够了。
 *
 * **工作目录没有可跳的设置页了**（W8-F2 第二轮）：它的入口在输入框左下角、
 * 只在任务档出现。所以摘要仍然报告它的状态（不说出来用户会以为自己配过了），
 * 但副标题要写清去哪改 —— 只说问题不给路，用户会去翻设置然后找不到。
 *
 * 页脚折叠成图标栏时文字全被隐藏，所以按钮本身必须有 tooltip（`tooltip` 属性），
 * 而展开态要能一眼看出「配置齐了没、后端通不通」。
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
  SlidersHorizontalIcon,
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
import {
  describeHealth,
  useAppState,
  type AppStateValue,
} from "@/lib/app-state"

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

/** 工作目录的一句话摘要。`missing` 要显眼——用户以为自己配过了。 */
function describeWorkspace(
  state: AppStateValue["workspace"]
): { label: string; tone: "ok" | "warn" | "pending" | "error" } {
  if (state.phase === "loading") {
    return { label: "读取设置", tone: "pending" }
  }
  if (state.phase === "error") {
    return { label: "设置读取失败", tone: "warn" }
  }
  const { state: dirState, problem } = state.data
  if (problem) {
    return { label: "设置文件有问题", tone: "error" }
  }
  if (dirState === "ok") {
    return { label: "工作目录已设置", tone: "ok" }
  }
  if (dirState === "missing") {
    return { label: "工作目录失效", tone: "error" }
  }
  return { label: "未设置工作目录", tone: "pending" }
}

export function NavUser() {
  const { isMobile } = useSidebar()
  const {
    health,
    refreshHealth,
    openSettings,
    authRequired,
    workspace,
    refreshWorkspace,
  } = useAppState()
  const providers = useProviders()
  const status = describeHealth(health)
  const providerStatus = describeProviders(providers.state)
  const workspaceStatus = describeWorkspace(workspace)

  // 摘要优先级见文件头表格。写成一个列表而不是嵌套三元，是为了让"哪一条压过
  // 哪一条"在代码里是显式的、可读的。
  const headline =
    status.tone === "error"
      ? { label: "后端未连接", tone: "error" as const }
      : workspaceStatus.tone === "error"
        ? workspaceStatus
        : workspaceStatus.tone === "pending" &&
            workspaceStatus.label === "未设置工作目录"
          ? workspaceStatus
          : providerStatus

  const HeadlineIcon =
    headline.tone === "ok"
      ? CircleCheckIcon
      : headline.tone === "error" || headline.tone === "warn"
        ? CircleAlertIcon
        : LoaderCircleIcon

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
              tooltip="设置"
            >
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-sidebar-accent text-sidebar-accent-foreground">
                <SettingsIcon className="size-4" />
              </div>
              <div className="grid flex-1 text-left leading-tight">
                <span className="truncate font-medium text-sm">设置</span>
                <span className="truncate text-xs text-muted-foreground">
                  {headline.label}
                </span>
              </div>
              <ChevronsUpDownIcon className="ml-auto size-4" />
            </SidebarMenuButton>
          </DropdownMenuTrigger>

          <DropdownMenuContent
            className="w-64"
            side={isMobile ? "bottom" : "right"}
            align="end"
            sideOffset={4}
          >
            <DropdownMenuLabel className="flex flex-col gap-0.5">
              <span className="flex items-center gap-1.5 font-medium text-sm">
                <HeadlineIcon
                  className={
                    headline.tone === "pending"
                      ? "size-3.5 animate-spin"
                      : "size-3.5"
                  }
                />
                {headline.label}
              </span>
              <span className="truncate font-normal text-muted-foreground text-xs">
                {workspaceStatus.tone === "error" ||
                workspaceStatus.label === "未设置工作目录"
                  ? "在任务档的输入框左下角改"
                  : "本机应用设置，只存在服务端"}
              </span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />

            <DropdownMenuItem
              onSelect={() => {
                openSettings("providers")
              }}
            >
              <ProviderIcon />
              <span className="flex-1">模型提供商</span>
              <span className="shrink-0 text-muted-foreground text-xs">
                {providerStatus.label}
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
                // 三份数据一起重拉：用户点「重新检测」时想的是「整个界面刷新一下」，
                // 只重探 /healthz 会让侧栏说"已连接"而提供商仍显示旧的失败。
                refreshHealth()
                providers.refresh()
                refreshWorkspace()
              }}
            >
              {health.phase === "error" ? <ServerCrashIcon /> : <RefreshCwIcon />}
              重新检测
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => {
                openSettings("providers")
              }}
            >
              <SlidersHorizontalIcon />
              打开设置
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
