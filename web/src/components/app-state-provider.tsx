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

/** 全局状态的实际持有者：健康检查放在这一层，否则 5 个页面 + 页脚各查一次，会打出 6 个随时不同步的请求。 */
export function AppStateProvider({ children }: { children: React.ReactNode }) {
  // 初值直接是 loading，effect 里不必先 setState 一次「进入加载中」（set-state-in-effect 会拦，且那次渲染本来多余）。
  const [health, setHealth] = useState<HealthState>({ phase: "loading" })
  const [token, setToken] = useState<string>(() => getApiToken())
  const [settingsOpen, setSettingsOpen] = useState(false)
  // 只在第一次打开时翻成 true，之后不再回落：设置抽屉用 React.lazy 拆成独立 chunk，挂载即下载。
  const [settingsMounted, setSettingsMounted] = useState(false)
  // 初值 "providers" 而不是 "token"：令牌页只在启用鉴权时存在，默认指向不存在的页会闪一下。
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("providers")
  // 递增 nonce 让 refreshHealth 能强制重跑 effect，不用把 fetch 逻辑复制一份到回调里。
  const [probeNonce, setProbeNonce] = useState(0)
  const [workspace, setWorkspace] = useState<WorkingDirectoryState>({
    phase: "loading",
  })
  const [workspaceNonce, setWorkspaceNonce] = useState(0)

  // reportHealth 要读当前 phase 但不想放进依赖，所以镜像到 ref；用 effect 同步，渲染期写 ref 会被 lint 记为副作用。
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

  // 工作目录与健康探针同形状（AbortController + 静默忽略取消）；依赖带 token：先开页后填令牌时第一次必然 401，填完要自动重拉。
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
    // 状态切换放在事件回调里：符合 lint，且「点了刷新 → 立刻显示检测中」同步发生。
    setHealth({ phase: "loading" })
    setProbeNonce((current) => current + 1)
  }, [])

  const reportHealth = useCallback(
    (outcome: { ok: true } | { ok: false; error: ApiError }) => {
      if (!outcome.ok) {
        // 硬失败直接改口，不再发一次 /healthz：后端躺着时再探只会再失败一次。
        setHealth({ phase: "error", error: outcome.error })
        return
      }
      // 只在当前显示「未连接」时重探一次去拿 service/version（一个 200 拼不出 payload）。
      // 用 ref 读 phase 而非把 health 放进依赖：否则回调身份随 health 变化，而它又是各数据 hook 的依赖 ——
      // 失败一次就会多打一轮请求（改口 → 身份变 → effect 重跑 → 再失败）。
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

  // 后端要不要 token：health 没回来 / 探不通时按「不要」处理 —— 那时用户填了也连不上，多一个输入框只会让他以为没填对。
  const authRequired = health.phase === "ok" && health.payload.auth_required

  const openSettings = useCallback((tab: SettingsTab) => {
    setSettingsTab(tab)
    setSettingsOpen(true)
    setSettingsMounted(true)
  }, [])

  // 对外仍叫 `setSettingsOpen`：调用点多；语义上它多了「打开时顺带挂上懒加载抽屉」。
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
