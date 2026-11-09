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
 * 改已安装组件。
 *
 * 只过渡 `scale` / `rotate` / `opacity`：不写 `transition-all`（会把颜色与阴影
 * 也一起过渡），并给 `motion-reduce:` 一条不播放动画的路径 —— 两个图标在
 * 减少动效时各自处于静态终态，不会有元素停在"等着播放但永远不会播放"的透明状态。
 */

import { MoonIcon, SunIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { useThemeState } from "@/lib/theme"
import { cn } from "cn"

const ICON_MOTION =
  "col-start-1 row-start-1 size-4 transition-[scale,rotate,opacity] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useThemeState()
  const isDark = resolvedTheme === "dark"
  const label = isDark ? "切换到浅色主题" : "切换到深色主题"

  return (
    <Button
      variant="ghost"
      size="icon-sm"
      onClick={() => {
        setTheme(isDark ? "light" : "dark")
      }}
      aria-label={label}
      title={label}
    >
      <span className="inline-grid place-items-center">
        <SunIcon
          className={cn(
            ICON_MOTION,
            isDark ? "scale-0 rotate-90 opacity-0" : "scale-100 rotate-0 opacity-100"
          )}
        />
        <MoonIcon
          className={cn(
            ICON_MOTION,
            isDark ? "scale-100 rotate-0 opacity-100" : "scale-0 -rotate-90 opacity-0"
          )}
        />
      </span>
    </Button>
  )
}
