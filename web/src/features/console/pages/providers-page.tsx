import { ConsolePage } from "@/features/console/console-page"

/** 渠道：上游 provider 的增删改与连通性。P1 接 `/admin/providers` 系列。 */
export function ProvidersPage() {
  return (
    <ConsolePage title="渠道" hint="P1 接入数据">
      P0 只做骨架。这一页管理上游渠道（`data/providers.json` 里的条目）：列表、
      新增、编辑、删除、模型发现（`/admin/providers/models:discover`）与余额查询
      （`/admin/providers/&#123;id&#125;/balance`）。表单与聊天页设置里的 providers 分区共用
      同一套字段（F1：P2 抽共享表单，P1 先各自渲染）。
    </ConsolePage>
  )
}
