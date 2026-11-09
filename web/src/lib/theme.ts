/**
 * 主题状态：类型、Context、读取方式。Provider 组件在
 * `@/components/theme-provider.tsx`（拆开是为了满足 fast-refresh 的
 * `react/only-export-components` 规则 —— 一个文件里既导出组件又导出 hook 会告警）。
 *
 * 为什么自己写而不直接用 `next-themes` 的 `ThemeProvider`：
 * 它会在 React 树里渲染一段 `<script>` 来做首屏防闪，但浏览器**不会执行**
 * React 渲染出来的 script（React 19 还会每次渲染打一条 console error：
 * "Scripts inside React components are never executed"）。既然真正的防闪
 * 必须写在 `index.html` 的同步脚本里（那才是 HTML 解析阶段就执行的），
 * 这里就只保留状态与 DOM 同步，不重复插入脚本。
 *
 * `next-themes` 仍然是依赖，`ui/sonner.tsx` 在用它的 `useTheme` —— 没有 Provider
 * 时它返回默认值（`theme` 为 undefined），所以 `ThemedToaster` 会显式把
 * 本文件的 `resolvedTheme` 传给 `<Toaster theme={...}>` 覆盖掉。
 */

import { createContext, useContext } from "react"

/** 用户可选的三态；`system` 表示跟随 `prefers-color-scheme`。 */
export type Theme = "light" | "dark" | "system"

/** 实际生效的两态 —— 图标与 UI 只认这个。 */
export type ResolvedTheme = "light" | "dark"

/** 与 `index.html` 里那段同步脚本必须用同一个键，否则刷新会闪一下。 */
export const THEME_STORAGE_KEY = "theme"

export type ThemeStateValue = {
  theme: Theme
  resolvedTheme: ResolvedTheme
  setTheme: (next: Theme) => void
}

export const ThemeStateContext = createContext<ThemeStateValue | null>(null)

/**
 * 读当前主题。必须在 `<ThemeProvider>` 内使用 —— 和 `useAppState` 一样
 * 选择抛错而不是返回一个假的默认值：静默兜底会让"忘了包 Provider"这种
 * 错误表现成"切换按钮没反应"，很难查。
 */
export function useThemeState(): ThemeStateValue {
  const value = useContext(ThemeStateContext)
  if (!value) {
    throw new Error("useThemeState 必须在 <ThemeProvider> 内部使用")
  }
  return value
}

/** 读 localStorage 里的偏好；隐私模式或脏数据一律退化成 `system`。 */
export function readStoredTheme(): Theme {
  if (typeof window === "undefined") {
    return "system"
  }
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    return raw === "light" || raw === "dark" ? raw : "system"
  } catch {
    return "system"
  }
}

/** 把 `theme` 解析成实际生效的两态。 */
export function resolveTheme(theme: Theme): ResolvedTheme {
  if (theme !== "system") {
    return theme
  }
  if (typeof window === "undefined" || !window.matchMedia) {
    return "light"
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"
}

/** 把结果写到 `<html>` 上：`.dark` 类（对齐 index.css 的自定义变体）+ 原生控件配色。 */
export function applyTheme(resolved: ResolvedTheme): void {
  const root = document.documentElement
  root.classList.toggle("dark", resolved === "dark")
  root.style.colorScheme = resolved
}
