/**
 * 跨页面的全局状态：后端健康 + API token。
 *
 * 为什么用 context 而不是把 props 一路传下去：
 * 侧栏页脚、顶栏、以及后面每个页面的请求失败提示都要读这两样东西，
 * 逐层传会在中间塞进一堆与布局无关的参数。
 *
 * 为什么拆成两个文件（本文件 + `app-state-provider.tsx`）：
 * 这个仓的 oxlint 开了 `react-refresh/only-export-components`，一个文件里
 * 同时导出组件和 hook 会新增 warning；而基线的 6 个 warning 是第三方文件的，
 * 新增即回归。所以规范是：**能导出 hook 的文件不放组件**。
 */

import { createContext, useContext } from "react"

import type { ApiError, HealthPayload } from "@/lib/api"

export type HealthState =
  | { phase: "loading" }
  | { phase: "ok"; payload: HealthPayload }
  | { phase: "error"; error: ApiError }

export type AppStateValue = {
  health: HealthState
  /** 重新探测 /healthz；侧栏的"重试"和顶栏的刷新都调它。 */
  refreshHealth: () => void
  /**
   * 把别的页面观察到的事实汇报给健康探针。
   *
   * 为什么需要它：运行状态页每刷新一次就等于做了一次真实的连通性探测。
   * 不汇报的话会出现"这一页说无法连接到后端、侧栏说已连接"的自相矛盾；
   * 反过来，后端恢复后要点一次侧栏才肯改口。
   */
  reportHealth: (outcome: { ok: true } | { ok: false; error: ApiError }) => void
  /**
   * 后端是否要求 `X-API-Token`（来自 `/healthz` 的 `auth_required`）。
   *
   * health 尚未返回时给 false：宁可一开始不显示令牌输入框，也不要先闪出来
   * 再消失 —— 后者会让用户以为界面坏了。
   */
  authRequired: boolean
  /** 当前生效的 token（空串表示未配置）。 */
  token: string
  /** 保存并立即生效；传空串等于清除。 */
  saveToken: (next: string) => void
  /** 设置抽屉是否打开。里面有两页：访问令牌、模型提供商。 */
  settingsOpen: boolean
  setSettingsOpen: (open: boolean) => void
  /** 打开设置并直接落在某一页。左下角的「模型提供商」入口用这个。 */
  openSettings: (tab: SettingsTab) => void
  /** 当前选中哪一页。 */
  settingsTab: SettingsTab
  setSettingsTab: (tab: SettingsTab) => void
}

/**
 * 设置抽屉的两页。
 *
 * `token` 页只在后端配了 `API_TOKEN` 时才显示（见 settings-sheet.tsx）：
 * 没配时那一栏填什么都不影响任何请求，是纯噪音。
 */
export type SettingsTab = "token" | "providers"

export const AppStateContext = createContext<AppStateValue | null>(null)

/**
 * 读全局状态。故意在没有 Provider 时抛错，而不是返回一个"空"默认值：
 * 静默降级会让 token 设置点了没反应这类 bug 极难定位。
 */
export function useAppState(): AppStateValue {
  const value = useContext(AppStateContext)
  if (value === null) {
    throw new Error("useAppState 必须在 <AppStateProvider> 内部使用")
  }
  return value
}

/** 后端连通性的一行摘要，侧栏与顶栏共用，保证两处文案一致。 */
export function describeHealth(health: HealthState): {
  label: string
  detail: string
  tone: "ok" | "error" | "pending"
} {
  if (health.phase === "loading") {
    return { label: "检测中", detail: "正在连接后端", tone: "pending" }
  }
  if (health.phase === "ok") {
    return {
      label: "已连接",
      detail: `${health.payload.service} v${health.payload.version}`,
      tone: "ok",
    }
  }
  return {
    label: "未连接",
    detail: health.error.displayMessage,
    tone: "error",
  }
}
