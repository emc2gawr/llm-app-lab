import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import "../index.css"
import { ThemedToaster } from "@/components/themed-toaster"
import { ThemeProvider } from "@/components/theme-provider"

// 控制台（网关管理台）的第二个入口。样式与主题和聊天页共用 `index.css` 与
// `ThemeProvider`，所以两边的视觉变量天然一致 —— 首屏防闪靠 `console.html` 里的
// 同步脚本（React 渲染出来的 script 不会被执行）。
//
// P0 任务 2 的临时骨架：任务 3 换成 `<ConsoleApp />`（hash 路由 + 七页）。
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider>
      <div className="p-6 text-sm">控制台骨架</div>
      <ThemedToaster />
    </ThemeProvider>
  </StrictMode>
)
