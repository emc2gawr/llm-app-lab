/** 跨页面共享的后端健康与 API token 状态。 */

import { createContext, useContext } from "react"

import type {
  ApiError,
  HealthPayload,
  WorkingDirectoryResponse,
} from "@/lib/api"

export type HealthState =
  | { phase: "loading" }
  | { phase: "ok"; payload: HealthPayload }
  | { phase: "error"; error: ApiError }

/** 工作目录三态：三处显示共用一份，避免写后不同步与重复 GET。 */
export type WorkingDirectoryState =
  | { phase: "loading" }
  | { phase: "ready"; data: WorkingDirectoryResponse }
  | { phase: "error"; error: ApiError }

export type AppStateValue = {
  health: HealthState
  /** 重新探测 /healthz；侧栏的"重试"和顶栏的刷新都调它。 */
  refreshHealth: () => void
  /** 别的页面观察到连通性时回报，避免各页对后端状态的判断互相矛盾。 */
  reportHealth: (outcome: { ok: true } | { ok: false; error: ApiError }) => void
  /** 后端是否要求 `X-API-Token`；health 未返回时为 false，避免令牌框闪现。 */
  authRequired: boolean
  /** 当前生效的 token（空串表示未配置）。 */
  token: string
  /** 保存并立即生效；传空串等于清除。 */
  saveToken: (next: string) => void
  /** 设置抽屉是否打开。里面有三页：工作目录、模型提供商、访问令牌。 */
  settingsOpen: boolean
  setSettingsOpen: (open: boolean) => void
  /** 抽屉是否挂载过；懒加载 chunk 只在首次打开时拉，且不能随关闭卸载（会截断关闭动画）。 */
  settingsMounted: boolean
  /** 打开设置并直接落在某一页。左下角的设置入口和 401 提示都用这个。 */
  openSettings: (tab: SettingsTab) => void
  /** 当前选中哪一页。 */
  settingsTab: SettingsTab
  setSettingsTab: (tab: SettingsTab) => void
  /** 当前工作目录；输入框选择器与侧栏摘要共用。 */
  workspace: WorkingDirectoryState
  /** 重新拉一次。设置抽屉的"重试"与侧栏的"重新检测"都调它。 */
  refreshWorkspace: () => void
  /** 写接口的响应就是最新状态，直接落地，避免多一次 GET 与闪烁。 */
  applyWorkspace: (data: WorkingDirectoryResponse) => void
}

/**
 * 设置面板分区，按左栏顺序；`token` 只在后端配置了 `API_TOKEN` 时显示。
 * 工作目录不在这里，入口在输入框左下角。
 */
export type SettingsTab =
  | "providers"
  | "rag"
  | "mcp"
  | "usage"
  | "token"
  | "more"

export const AppStateContext = createContext<AppStateValue | null>(null)

/** 没有 Provider 时直接抛错：静默降级会让令牌设置失效这类问题难以定位。 */
export function useAppState(): AppStateValue {
  const value = useContext(AppStateContext)
  if (value === null) {
    throw new Error("useAppState 必须在 <AppStateProvider> 内部使用")
  }
  return value
}

/** 后端连通性摘要；侧栏与顶栏共用，保证文案一致。 */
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
