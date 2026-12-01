/**
 * 主题状态：类型、Context 与读取方式；Provider 在 `@/components/theme-provider.tsx`（为满足
 * react/only-export-components 而拆分）。首屏防闪只能靠 `index.html` 的同步脚本（React 渲染的
 * `<script>` 不会执行），所以不用 next-themes 的 Provider；这里只做状态与 DOM 同步。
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

/** 读当前主题；必须在 `<ThemeProvider>` 内使用（静默兜底会让忘包 Provider 表现成按钮没反应）。 */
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
