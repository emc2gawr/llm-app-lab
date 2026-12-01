/**
 * 主题 Provider：维护 light / dark / system 三态，把解析结果同步到 `<html>`（首屏防闪由 `index.html` 的同步脚本打底）。
 * 系统偏好用 `useSyncExternalStore` 读而不是 `useEffect` + `setState`：后者多跑一次渲染并触发 set-state-in-effect。
 */

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react"

import {
  applyTheme,
  readStoredTheme,
  resolveTheme,
  ThemeStateContext,
  THEME_STORAGE_KEY,
  type ResolvedTheme,
  type Theme,
  type ThemeStateValue,
} from "@/lib/theme"

const DARK_QUERY = "(prefers-color-scheme: dark)"

function subscribeToSystemTheme(onChange: () => void): () => void {
  if (typeof window === "undefined" || !window.matchMedia) {
    return () => {}
  }
  const query = window.matchMedia(DARK_QUERY)
  query.addEventListener("change", onChange)
  return () => {
    query.removeEventListener("change", onChange)
  }
}

function getSystemTheme(): ResolvedTheme {
  if (typeof window === "undefined" || !window.matchMedia) {
    return "light"
  }
  return window.matchMedia(DARK_QUERY).matches ? "dark" : "light"
}

/** 服务端渲染时用这个快照；本项目是纯 CSR，只为了满足 hook 的签名。 */
function getServerTheme(): ResolvedTheme {
  return "light"
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(readStoredTheme)
  const systemTheme = useSyncExternalStore(subscribeToSystemTheme, getSystemTheme, getServerTheme)

  // `theme` 是用户选择，`resolvedTheme` 是实际生效的两态。跟随系统时后者随媒体查询变。
  const resolvedTheme: ResolvedTheme = theme === "system" ? systemTheme : resolveTheme(theme)

  useEffect(() => {
    // 只是把状态写到 DOM（外部系统），不 setState —— 这正是 effect 该做的事。
    applyTheme(resolvedTheme)
  }, [resolvedTheme])

  const setTheme = useCallback((next: Theme) => {
    setThemeState(next)
    // 立刻落地，不等 effect：点击后如果中间隔一帧，按钮图标会和页面底色错位。
    applyTheme(resolveTheme(next))
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next)
    } catch {
      // 隐私模式下写不进去：本次会话内仍然生效，只是刷新后回到系统默认。
    }
  }, [])

  const value = useMemo<ThemeStateValue>(
    () => ({ theme, resolvedTheme, setTheme }),
    [theme, resolvedTheme, setTheme]
  )

  return <ThemeStateContext.Provider value={value}>{children}</ThemeStateContext.Provider>
}
