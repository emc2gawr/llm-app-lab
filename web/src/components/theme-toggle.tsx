/**
 * 主题切换按钮：浅色 ⇄ 深色；`system` 是「从没点过」的初始态，不单独给按钮（回到跟随系统清掉 localStorage 即可）。
 * 两个图标叠在同一网格单元（`[grid-area:1/1]`）而不是 absolute —— `ui/button.tsx` 没有 `relative`，硬加等于改已安装组件。
 * 动效直接用 vendor 的 `iconSwap` 三件套，自带 `motion-reduce:transition-none`。
 */

import { MoonIcon, SunIcon } from "lucide-react"
import { cn } from "cn"

import {
  iconSwap,
  iconSwapIn,
  iconSwapOut,
} from "@/components/assistant-ui/elements/surfaces"
import { Button } from "@/components/ui/button"
import { useThemeState } from "@/lib/theme"

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useThemeState()
  const isDark = resolvedTheme === "dark"
  const label = isDark ? "切换到浅色主题" : "切换到深色主题"

  return (
    <Button
      variant="ghost"
      size="icon-sm"
      className="text-muted-foreground hover:text-foreground"
      onClick={() => {
        setTheme(isDark ? "light" : "dark")
      }}
      aria-label={label}
      title={label}
    >
      <span className="grid place-items-center">
        <SunIcon
          className={cn(iconSwap, "size-3.5", isDark ? iconSwapOut : iconSwapIn)}
        />
        <MoonIcon
          className={cn(iconSwap, "size-3.5", isDark ? iconSwapIn : iconSwapOut)}
        />
      </span>
    </Button>
  )
}
