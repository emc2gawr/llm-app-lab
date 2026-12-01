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
 * 控制台的八个页面与侧栏元数据。
 *
 * 为什么放在 feature 里而不是 `src/console/`：`ConsoleRoute` 的类型和导航项是
 * 控制台**自己的**领域数据（P1 之后每页都要接数据），而 `src/console/router.tsx`
 * 只是把 hash 映射成这些 id 的一层薄壳。反过来依赖（feature 反向 import 路由）会让
 * 「新增一页」变成两处改动。
 *
 * 顺序即侧栏顺序：仪表盘（看整体）→ 渠道 / 模型（配置上游）→ 调试场（自己试一下）
 * → 日志 / 账单 / 审计（看发生了什么）→ 系统（运维参数）。H1「Playground 不排期」
 * 已被 W12 的 P4 拍板覆盖（2026-12-02），所以这里多了一页。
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
