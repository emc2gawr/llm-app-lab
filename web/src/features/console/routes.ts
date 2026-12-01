import {
  BoxesIcon,
  FlaskConicalIcon,
  LayersIcon,
  LayoutDashboardIcon,
  ScrollTextIcon,
  Settings2Icon,
  ShieldCheckIcon,
  WalletIcon,
} from "lucide-react"

/**
 * 控制台八个页面与侧栏元数据；数组顺序即侧栏顺序。
 */
export const NAV_ITEMS = [
  { id: "dashboard", title: "仪表盘", icon: LayoutDashboardIcon },
  { id: "providers", title: "渠道", icon: LayersIcon },
  { id: "models", title: "模型", icon: BoxesIcon },
  { id: "playground", title: "调试场", icon: FlaskConicalIcon },
  { id: "logs", title: "日志", icon: ScrollTextIcon },
  { id: "billing", title: "账单", icon: WalletIcon },
  { id: "audit", title: "审计", icon: ShieldCheckIcon },
  { id: "system", title: "系统", icon: Settings2Icon },
] as const

export type ConsoleRoute = (typeof NAV_ITEMS)[number]["id"]

/** 空 hash / 未知 hash 的落点。 */
export const DEFAULT_ROUTE: ConsoleRoute = "dashboard"
