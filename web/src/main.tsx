import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import "./index.css"
import App from "./App.tsx"
import { ThemedToaster } from "@/components/themed-toaster"
import { ThemeProvider } from "@/components/theme-provider"

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {/* ThemeProvider 必须在最外层：`index.css` 里定义了 `.dark` 变量表和
        `@custom-variant dark (&:is(.dark *))`，但没有任何代码会去加这个类 ——
        深色主题在 Module 5 之前一直是死的。首屏防闪由 `index.html` 的同步
        脚本负责（React 渲染出来的 script 不会被执行），这里管运行期切换。 */}
    <ThemeProvider>
      <App />
      {/* Toaster 挂在 App 外面：它要能在任何页面（包括 App 卸载时）继续显示
          toast，且不参与页面布局。 */}
      <ThemedToaster />
    </ThemeProvider>
  </StrictMode>
)
