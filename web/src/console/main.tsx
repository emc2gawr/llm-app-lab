import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import "../index.css"
import { ThemedToaster } from "@/components/themed-toaster"
import { ThemeProvider } from "@/components/theme-provider"
import { TokenGate } from "@/features/console/token-gate"
import { ConsoleApp } from "./app"

// 控制台入口：与聊天页共用 index.css / ThemeProvider；首屏防闪靠 console.html 的同步脚本。
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {/* 与 `main.tsx` 同序：ThemeProvider 在最外层（运行期切换主题），Toaster 挂在
        页面之外（任何页面都能弹 toast，且不参与布局）。 */}
    <ThemeProvider>
      {/* 令牌门在外层：没验证通过时连路由和页面都不挂载，
          避免它们各自发请求、各自 401。Toaster 留在门外，
          验证失败的 toast 也要能弹。 */}
      <TokenGate>
        <ConsoleApp />
      </TokenGate>
      <ThemedToaster />
    </ThemeProvider>
  </StrictMode>
)
