import { ConsolePage } from "@/features/console/console-page"

/** 日志：逐条请求记录。P1 用 `/admin/audit`，P3 才有持久化的请求日志。 */
export function LogsPage() {
  return (
    <ConsolePage title="日志" hint="P1 接入数据">
      P0 只做骨架。这一页按时间倒序列出请求：时间、渠道、模型、状态码、耗时、
      token 数、错误原因。P1 先用内存里的 `/admin/audit` 记录；跨进程的持久化检索
      要等 P3 把用量落进 `data/usage.sqlite3`（D1：30 天保留）。
      页面不展示对话正文与完整密钥。
    </ConsolePage>
  )
}
