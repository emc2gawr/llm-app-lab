import { ConsolePage } from "@/features/console/console-page"

/** 账单：花费与余额。P1 接 `/admin/usage` 与 `/admin/balance`。 */
export function BillingPage() {
  return (
    <ConsolePage title="账单" hint="P1 接入数据">
      P0 只做骨架。这一页按天/按渠道汇总花费与 token 用量（`/admin/usage`），
      并显示各渠道余额（`/admin/balance`、`/admin/providers/&#123;id&#125;/balance`）。
      余额查询失败按「未知」显示而不是 0 —— 后端那条路径的约定是回 200 + `ok:false`，
      前端不能把「查不到」画成「没钱了」。
    </ConsolePage>
  )
}
