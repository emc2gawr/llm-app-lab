import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// 开发期代理到后端，避免 CORS 差异。
const BACKEND = process.env.VITE_BACKEND ?? "http://127.0.0.1:8000"

export default defineConfig({
  base: process.env.VITE_BASE ?? "/",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: [
      { find: /^@\//, replacement: `${path.resolve(import.meta.dirname, "./src")}/` },
      // katex 的 `exports` 同时暴露 ESM 与 CJS 入口，mhchem 又以相对路径引 `../katex.mjs`，
      // 打包器会把两者当成两个模块：mhchem 注册的 `\ce` 落不到渲染用的实例上。这里统一到 ESM 文件。
      {
        find: /^katex$/,
        replacement: path.resolve(import.meta.dirname, "./node_modules/katex/dist/katex.mjs"),
      },
    ],
  },
  server: {
    port: 5173,
    proxy: {
      "/v1": { target: BACKEND, changeOrigin: true },
      "/admin": { target: BACKEND, changeOrigin: true },
      "/healthz": { target: BACKEND, changeOrigin: true },
      "/metrics": { target: BACKEND, changeOrigin: true },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    // base 由调用方用 VITE_BASE 指定：开发要 `/`，挂到 `/app/` 要 `/app/`。
  },
})
