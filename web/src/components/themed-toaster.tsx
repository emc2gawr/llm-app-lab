/**
 * 跟随主题的 Toaster：`ui/sonner.tsx` 内部用 next-themes 的 `useTheme`，本项目换成了自己的 `ThemeProvider`，所以在这里显式传 `theme`。
 * `toastOptions` 是**整个替换**（`{...props}` 展开在基件之后），所以 `cn-toast` 必须重写一遍，漏掉就丢了图标与布局的挂载点。
 * 圆角写在 `ui/sonner.tsx` 的 `--border-radius` 里（sonner 的 `[data-styled]` 特异性更高），这里的 `rounded-2xl` 只是兜底。
 */

import { Toaster } from "@/components/ui/sonner"
import { useThemeState } from "@/lib/theme"

export function ThemedToaster() {
  const { resolvedTheme } = useThemeState()
  return (
    <Toaster
      theme={resolvedTheme}
      position="bottom-right"
      toastOptions={{
        classNames: {
          toast:
            "cn-toast rounded-2xl border border-border/60 text-[13px] shadow-lg shadow-black/[0.06] dark:shadow-black/30",
          title: "text-[13px] font-medium tracking-tight",
          description: "text-xs text-muted-foreground leading-relaxed",
          actionButton: "rounded-full",
          cancelButton: "rounded-full",
        },
      }}
    />
  )
}
