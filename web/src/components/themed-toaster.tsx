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
 *
 * 关于 `toastOptions`：`ui/sonner.tsx` 自己传了一份
 * `{ classNames: { toast: "cn-toast" } }`，而 `{...props}` 展开在它之后 ——
 * 也就是说这里传的对象是**整个替换**掉那份，不是合并。所以 `cn-toast`
 * 必须在这里重新写一遍：它是 ui/sonner.tsx 那套图标与布局的挂载点，
 * 漏掉就等于把基件的默认样式一起丢了。
 *
 * 表面读成一张纸（DESIGN.md 规则 1/2）：`rounded-2xl border-border/60`
 * 与 `panel`/`dropdown-menu` 同一档，不用 `--normal-border` 直接给的
 * `var(--border)` 实色 —— 提示条是浮起来的独立一层，边界要更淡。
 *
 * 关于圆角为什么写在 `ui/sonner.tsx` 的 `--border-radius` 里而不是这里：
 * sonner 自己的 CSS 有 `[data-sonner-toast][data-styled=true]{border-radius:var(--border-radius)}`，
 * 特异性 (0,2,0) 压过 Tailwind 的 `rounded-2xl` 类 (0,1,0)。在这里写圆角类是无效的，
 * 已经改成在基件里把 `--border-radius` 设为 `1rem`（= 16px = rounded-2xl）。
 * 下面的 `rounded-2xl` 保留只是为了在变量失效时有兜底观感。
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
