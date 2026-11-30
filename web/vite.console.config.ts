import fs from "node:fs"
import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig, type Plugin } from "vite"

// 控制台（网关管理台）的独立构建配置：入口是 `web/console.html`，产物到
// `dist-console/`。为什么不和聊天页共用一个 config 的「双 input」：两个前端的产物
// 目录会混在一起，而 `dist/` 是要打进 wheel 并挂到 `/app` 的 —— 控制台的资产会跟着
// 一起被打进包里。
//
// 开发期控制台跑 5174（聊天页是 5173），代理规则与聊天页保持一致。
const BACKEND = process.env.VITE_BACKEND ?? "http://127.0.0.1:8000"

/**
 * 把产物里的 `console.html` 改名成 `index.html`。
 *
 * Vite 对 HTML 入口按「相对 `root` 的路径」原样输出，入口叫 `console.html` 产物就是
 * `dist-console/console.html`。但后端（`create_app`）判断「产物可挂」的条件是目录里有
 * `index.html`，`StaticFiles(html=True)` 也只认 `index.html` —— 不改名的话 `/console/`
 * 就是 404，只能走 `/console/console.html`，和「一个目录一个入口」的约定不符。
 *
 * 为什么在 `writeBundle` 里 `fs.renameSync` 而不是在 `generateBundle` 里改 bundle 的
 * fileName：Vite 8 的打包器不认「直接给 bundle 加键」这种做法（试过，文件会被删掉而
 * 新名字不落盘）。产物已经写完再改名，一步到位，也不需要第二条构建。
 */
function consoleHtmlAsIndex(): Plugin {
  return {
    name: "console-html-as-index",
    enforce: "post",
    writeBundle(options, bundle) {
      if (bundle["console.html"] === undefined) {
        return
      }
      const outDir = options.dir ?? path.resolve(import.meta.dirname, "dist-console")
      fs.renameSync(path.join(outDir, "console.html"), path.join(outDir, "index.html"))
    },
  }
}

export default defineConfig({
  // 写死 `"./"`，不吃 `VITE_BASE`：控制台是 hash 路由（`/console/#/logs`），任意子
  // 路径下刷新都不需要服务端回退，而这一点成立的前提就是产物里全是相对路径。
  base: "./",
  plugins: [react(), tailwindcss(), consoleHtmlAsIndex()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  server: {
    port: 5174,
    proxy: {
      "/v1": { target: BACKEND, changeOrigin: true },
      "/admin": { target: BACKEND, changeOrigin: true },
      "/healthz": { target: BACKEND, changeOrigin: true },
      "/metrics": { target: BACKEND, changeOrigin: true },
    },
  },
  build: {
    outDir: "dist-console",
    sourcemap: false,
    rollupOptions: {
      // 关键：默认入口是项目根的 `index.html`；不显式指定就会把聊天页打进来。
      input: path.resolve(import.meta.dirname, "console.html"),
    },
  },
})
