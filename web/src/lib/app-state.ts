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

import type {
  ApiError,
  HealthPayload,
  WorkingDirectoryResponse,
} from "@/lib/api"

export type HealthState =
  | { phase: "loading" }
  | { phase: "ok"; payload: HealthPayload }
  | { phase: "error"; error: ApiError }

/**
 * 工作目录的三态。
 *
 * 它放在全局状态里，而不是让每个要用它的组件各自 `useWorkingDirectory()`：
 * 这个仓里现在有三处要显示工作目录（侧栏页脚摘要、输入框选择器、设置抽屉），
 * 各自持一份会有两个真问题 ——
 *
 * 1. **写后不同步**。在输入框里改完目录，侧栏摘要还写着"未设置工作目录"，
 *    直到用户手动刷新页面。这个 bug 我实测撞到过。
 * 2. **三份 GET**。打开对话页要打三次 `/admin/settings`，而它是个几乎不变的
 *    配置。放在这一层只打一次。
 */
export type WorkingDirectoryState =
  | { phase: "loading" }
  | { phase: "ready"; data: WorkingDirectoryResponse }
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
  /** 设置抽屉是否打开。里面有三页：工作目录、模型提供商、访问令牌。 */
  settingsOpen: boolean
  setSettingsOpen: (open: boolean) => void
  /**
   * 设置抽屉**是否已经挂载过**（打开过一次就永远为 true）。
   *
   * 抽屉是懒加载的（七个分区的代码不小），挂载就会拉 chunk。用「打开过」而不是
   * 「当前打开」来决定挂载，是为了保住关闭动画：跟着 `settingsOpen` 卸载会在
   * 关闭动画播到一半时把节点摘掉。
   */
  settingsMounted: boolean
  /** 打开设置并直接落在某一页。左下角的设置入口和 401 提示都用这个。 */
  openSettings: (tab: SettingsTab) => void
  /** 当前选中哪一页。 */
  settingsTab: SettingsTab
  setSettingsTab: (tab: SettingsTab) => void
  /**
   * 当前工作目录。三处显示共用同一份，写操作之后一起变。
   *
   * 为什么不放进设置抽屉的局部状态：工作目录不是"设置页的参数"，而是
   * **输入框旁边那个选择器的值**——它属于每一次提问，不属于某一页。
   */
  workspace: WorkingDirectoryState
  /** 重新拉一次。设置抽屉的"重试"与侧栏的"重新检测"都调它。 */
  refreshWorkspace: () => void
  /**
   * 把写接口的响应直接落地。
   *
   * `PUT` / `DELETE` 的响应体就是最新完整状态，所以写完之后不需要再 GET 一次；
   * 补一次 GET 除了多一个 RTT，在"刚保存完、目录又被删了"这种时序里还会让
   * 界面闪一下"目录找不到了"，用户会以为是保存动作弄坏的。
   */
  applyWorkspace: (data: WorkingDirectoryResponse) => void
}

/**
 * 设置面板的五个分区，按左栏自上而下的顺序排。
 *
 * - `providers`：模型提供商（运行时登记第三方 OpenAI 兼容网关）
 * - `rag`：向量与精排（embedding / reranker 用哪个后端、哪个模型）
 * - `mcp`：MCP 服务器（把别人写好的一套工具接进来给模型用）
 * - `usage`：使用量与账单（本进程启动以来的 token、成本、延迟与最近调用）
 * - `more`：更多（通往网关管理台 `/console/` 的入口，见 `more-section.tsx`）
 * - `token`：访问令牌，**只在后端配了 `API_TOKEN` 时才显示**
 *   （见 `settings-dialog.tsx` 的 `NAV_GROUPS`）：没配时那一栏填什么都不
 *   影响任何请求，是纯噪音。
 *
 * 2026-11-16：从「右侧抽屉 + 顶部三个 tab」改成「居中大弹窗 + 左栏分类导航」。
 * 原来的 `ops` 页（运行状态）已删除，它的主体「用量与账单」变成了这里的
 * `usage` 分区 —— 这也是 `usage` 排在 `mcp` 之后而不是最前的原因：它继承的是
 * 那一页的位置，不是凭空新增的一页。
 *
 * **工作目录不在这里**：它决定模型能读哪些文件，属于「这次提问要不要用
 * 工具」的一部分，入口在输入框左下角（只有任务档出现）。
 */
export type SettingsTab =
  | "providers"
  | "rag"
  | "mcp"
  | "usage"
  | "token"
  | "more"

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
