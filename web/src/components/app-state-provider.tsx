import { useCallback, useEffect, useMemo, useRef, useState } from "react"

import {
  ApiError,
  fetchHealth,
  fetchWorkingDirectory,
  getApiToken,
  setApiToken,
  type HealthPayload,
  type WorkingDirectoryResponse,
} from "@/lib/api"
import {
  AppStateContext,
  type AppStateValue,
  type HealthState,
  type SettingsTab,
  type WorkingDirectoryState,
} from "@/lib/app-state"

/**
 * 全局状态的实际持有者。
 *
 * 健康检查放在这一层而不是每个页面各查一次：侧栏页脚要显示它，
 * 5 个页面也都要判断"后端通不通"，各查各的会打出 6 个随时不同步的请求。
 */
export function AppStateProvider({ children }: { children: React.ReactNode }) {
  // 初值直接就是 loading，所以 effect 里不需要先 setState 一次"进入加载中"。
  // （oxlint 的 react/set-state-in-effect 会拦同步 setState，且那次渲染本来
  //   就是多余的 —— 首帧的 UI 与"刚进入 loading"完全一样。）
  const [health, setHealth] = useState<HealthState>({ phase: "loading" })
  const [token, setToken] = useState<string>(() => getApiToken())
  const [settingsOpen, setSettingsOpen] = useState(false)
  // 和 `settingsOpen` 的区别：这个只在第一次打开时翻成 true，之后不再回落。
  // 设置抽屉用 React.lazy 拆成了独立 chunk，挂载即下载 —— 从没点开过设置的人
  // 不该为模型表单和 RAG 开关付这份流量。
  const [settingsMounted, setSettingsMounted] = useState(false)
  // 初值 "providers" 而不是 "token"：令牌页只在后端启用鉴权时存在，默认指向
  // 一个可能不存在的页会让打开瞬间闪一下再纠正。提供商页永远在。
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("providers")
  // 递增的 nonce 让 refreshHealth 能强制重跑 effect，而不用把 fetch 逻辑
  // 复制一份到回调里（那份副本迟早会和 effect 里的版本不一致）。
  const [probeNonce, setProbeNonce] = useState(0)
  const [workspace, setWorkspace] = useState<WorkingDirectoryState>({
    phase: "loading",
  })
  const [workspaceNonce, setWorkspaceNonce] = useState(0)

  // reportHealth 要读"当前 phase"但不想把它放进依赖（理由见该回调内注释），
  // 所以镜像一份到 ref。用 effect 同步而不是渲染期直接赋值：
  // 渲染期写 ref 在 React 19 的严格模式下会被 lint 记为副作用。
  const healthPhaseRef = useRef<HealthState["phase"]>("loading")
  useEffect(() => {
    healthPhaseRef.current = health.phase
  }, [health.phase])

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchHealth(controller.signal)
      .then((payload: HealthPayload) => {
        if (!cancelled) {
          setHealth({ phase: "ok", payload })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        // 主动取消不算故障，保持原状态即可。
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setHealth({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [probeNonce])

  // 工作目录：与健康探针同样的形状（AbortController + 静默忽略取消）。
  // 依赖里带 token：先打开对话页再填令牌的话，第一次请求必然是 401，
  // 填完令牌必须自动重拉，否则选择器会一直显示"工作目录未知"。
  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchWorkingDirectory(controller.signal)
      .then((data: WorkingDirectoryResponse) => {
        if (!cancelled) {
          setWorkspace({ phase: "ready", data })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setWorkspace({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [workspaceNonce, token])

  const refreshWorkspace = useCallback(() => {
    setWorkspace({ phase: "loading" })
    setWorkspaceNonce((current) => current + 1)
  }, [])

  const applyWorkspace = useCallback((data: WorkingDirectoryResponse) => {
    setWorkspace({ phase: "ready", data })
  }, [])

  const refreshHealth = useCallback(() => {
    // 状态切换放在事件回调里（而不是 effect 里），既符合 lint 规则，
    // 也让"点了刷新 → 立刻显示检测中"是同步发生的，不会有一帧空白。
    setHealth({ phase: "loading" })
    setProbeNonce((current) => current + 1)
  }, [])

  const reportHealth = useCallback(
    (outcome: { ok: true } | { ok: false; error: ApiError }) => {
      if (!outcome.ok) {
        // 观察到硬失败：直接改口，不再发一次 /healthz。
        // 后端躺着的时候再探测一次只会再失败一次，白等一个 RTT。
        setHealth({ phase: "error", error: outcome.error })
        return
      }
      // 观察到成功：只有当前显示"未连接"时才值得重探一次去拿
      // service/version 那两行详情（只看到一个 200 拼不出 payload）。
      // 用 ref 读当前 phase 而不是把 health 放进依赖：后者会让本回调的身份
      // 随 health 变化，而它又是每个数据 hook（`use-providers`、`use-index-info`、
      // `use-usage-data` 等）effect 的依赖 —— 失败一次就会多打一轮请求
      // （改口 → 身份变 → effect 重跑 → 再失败）。
      if (healthPhaseRef.current === "error") {
        setHealth({ phase: "loading" })
        setProbeNonce((current) => current + 1)
      }
    },
    []
  )

  const saveToken = useCallback((next: string) => {
    setApiToken(next)
    setToken(getApiToken())
  }, [])

  // 后端要不要 token。health 还没回来 / 探不通时按"不要"处理：
  // 探不通的情况下就算真配了 token，用户填了也连不上，多显示一个输入框
  // 只会让他以为是自己没填对。
  const authRequired = health.phase === "ok" && health.payload.auth_required

  const openSettings = useCallback((tab: SettingsTab) => {
    setSettingsTab(tab)
    setSettingsOpen(true)
    setSettingsMounted(true)
  }, [])

  // 对外仍然叫 `setSettingsOpen`：调用点多，改名没有收益；语义上它多了一件事 ——
  // 打开时顺带把懒加载的抽屉挂上。
  const setSettingsOpenAndMount = useCallback((open: boolean) => {
    setSettingsOpen(open)
    if (open) {
      setSettingsMounted(true)
    }
  }, [])

  const value = useMemo<AppStateValue>(
    () => ({
      health,
      refreshHealth,
      reportHealth,
      authRequired,
      token,
      saveToken,
      settingsOpen,
      setSettingsOpen: setSettingsOpenAndMount,
      settingsMounted,
      openSettings,
      settingsTab,
      setSettingsTab,
      workspace,
      refreshWorkspace,
      applyWorkspace,
    }),
    [
      health,
      refreshHealth,
      reportHealth,
      authRequired,
      token,
      saveToken,
      settingsOpen,
      setSettingsOpenAndMount,
      settingsMounted,
      openSettings,
      settingsTab,
      workspace,
      refreshWorkspace,
      applyWorkspace,
    ]
  )

  return (
    <AppStateContext.Provider value={value}>
      {children}
    </AppStateContext.Provider>
  )
}
