/**
 * 跟随主题的 Toaster。
 *
 * 为什么单独一个文件：`main.tsx` 只有副作用（`createRoot(...).render(...)`），
 * 在里面顺手定义一个组件会让 `react(only-export-components)` 认为这个文件
 * "既导出组件又做别的事" —— 本项目 oxlint 的警告基线是 6 条（全在第三方文件里），
 * 多一条就是回归。拆出来也顺便让这个组件能被单独复用。
 *
 * 为什么不直接用 `ui/sonner.tsx` 的默认行为：它内部用 `next-themes` 的 `useTheme`，
 * 而本项目换成了自己的 `ThemeProvider`（理由见 `lib/theme.ts` 顶部），那个 hook
 * 会返回默认值（`theme` 为 undefined）。`ui/sonner.tsx` 的 `{...props}` 在
 * `theme` 之后展开，所以这里传的 `theme` 会覆盖它的取值。
 */

import { Toaster } from "@/components/ui/sonner"
import { useThemeState } from "@/lib/theme"

export function ThemedToaster() {
  const { resolvedTheme } = useThemeState()
  return <Toaster theme={resolvedTheme} position="bottom-right" />
}
