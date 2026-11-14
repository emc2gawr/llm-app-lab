/**
 * 主题切换按钮：浅色 ⇄ 深色。
 *
 * 三态里只有两种会由这个按钮产生（light / dark）；`system` 是"从没点过"时的
 * 初始状态，由 `index.html` 的同步脚本与 `ThemeProvider` 一起跟随系统。
 * 不给 system 一个独立按钮，是因为运营台上"跟随系统"是默认行为而不是一个
 * 需要反复切换的模式；要回到跟随系统，清掉 localStorage 的 `theme` 即可。
 *
 * 两个图标叠在同一个网格单元里做交叉淡入淡出，而不是 `absolute` —— 后者要求
 * 父级是 `relative`，而 `ui/button.tsx` 的基础类里没有 `relative`，硬加就等于
 * 改已安装组件。`iconSwap` 里的 `[grid-area:1/1]` 正是"两个图标占同一格"，
 * 也是按钮宽度从不变化的原因：换图标时换的是格子里的内容，不是格子的尺寸。
 *
 * 动效直接用 vendor 的三件套（`iconSwap` + `iconSwapIn` / `iconSwapOut`）：
 * 退出态缩到四分之一并加一点模糊，比单纯淡出更像"图标被换掉了"而不是
 * "图标消失了"。这套常量自带 `motion-reduce:transition-none`，减少动效时
 * 两个图标各自停在静态终态，不会有元素卡在"等着播放但永远不会播放"的透明状态。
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
