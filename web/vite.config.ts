import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// 开发时前端跑 5173，后端跑 8000。
// 代理 /v1、/admin、/healthz、/metrics 到后端，避免开发期处理 CORS 与 token 注入差异。
const BACKEND = process.env.VITE_BACKEND ?? "http://127.0.0.1:8000"

export default defineConfig({
  base: process.env.VITE_BASE ?? "/",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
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
    // base 不写死：开发（pnpm dev）要 `/`，装到后端 `/app/` 下要 `/app/`，
    // 由调用方用 VITE_BASE 指定（Dockerfile 与 scripts/docker_smoke.sh 都带了这个变量）。
    // 写死任一个都会让另一条路径白屏 —— 引用 `/assets/...` 而文件在 `/app/assets/...`。
  },
})
