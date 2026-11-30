import { ConsolePage } from "@/features/console/console-page"

/** 模型：全部可用模型及其归属渠道。P1 接 `/v1/models` + 各渠道的模型列表。 */
export function ModelsPage() {
  return (
    <ConsolePage title="模型" hint="P1 接入数据">
      P0 只做骨架。这一页把所有渠道的模型摊平成一个清单（`/v1/models` 是运行期真源），
      并标出每个模型来自哪个渠道、是否配置了价格。价格表是**只读**的（B1：不新增
      `/admin/pricing`，P0-P3 都不做编辑入口）。
    </ConsolePage>
  )
}
