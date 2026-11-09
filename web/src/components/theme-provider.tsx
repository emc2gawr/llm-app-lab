/**
 * 主题 Provider：维护 light / dark / system 三态，并把解析结果同步到 `<html>`。
 *
 * 首屏由 `index.html` 里的同步脚本打底（那份脚本在 HTML 解析阶段就执行，
 * 是唯一能真正防闪的位置）。这里负责运行期的三件事：
 *   1. 记住用户选择（localStorage，键见 `THEME_STORAGE_KEY`）；
 *   2. 跟随系统时监听 `prefers-color-scheme` 变化；
 *   3. 每次解析结果变了就把 `.dark` 类与 `color-scheme` 写到根元素上。
 *
 * 系统偏好用 `useSyncExternalStore` 读，而不是 `useEffect` + `setState`：
 * 后者会在挂载后多跑一次渲染，并且会触发 `react(set-state-in-effect)` ——
 * 本项目 oxlint 的警告基线是 6 条（全是第三方文件），多一条就是回归。
 * `useSyncExternalStore` 本来就是为"订阅浏览器外部状态"设计的，首帧就能
 * 拿到正确的值，不会先渲染浅色再跳到深色。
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
