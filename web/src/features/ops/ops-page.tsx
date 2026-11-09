/**
 * ③ 运行状态页。
 *
 * 四个区域对应四个数据来源：用量账本、熔断与并发、运行指标原文、
 * 日志追踪。整页共用一个刷新按钮，三个端点并发拉取（见 use-ops-data.ts）。
 *
 * 为什么把 `/metrics` 保留成纯文本而不解析：它是 Prometheus 的 exposition 格式，
 * 解析成表格就得自己实现一套半吊子 parser，还会丢掉 counter/histogram 的类型语义。
 * 运维要看的就是原文。
 */

import { RefreshCwIcon } from "lucide-react"

import { PageHeader } from "@/components/page-header"
import { StateError, StateLoading, StateLoadingKpi } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Panel, PanelGroup } from "@/components/panel"
import {
  MetricsSection,
  ResilienceSection,
  TraceSection,
  UsageSection,
} from "@/features/ops/ops-sections"
import { useOpsData } from "@/features/ops/use-ops-data"
import { useAppState } from "@/lib/app-state"

export function OpsPage() {
  const { state, refresh } = useOpsData()
  const { setTokenSheetOpen } = useAppState()

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="运行状态"
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={refresh}
            disabled={state.phase === "loading"}
          >
            <RefreshCwIcon />
            刷新
          </Button>
        }
      />

      {state.phase === "loading" ? <OpsLoading /> : null}

      {state.phase === "error" ? (
        <Panel title="加载失败">
          <StateError
            error={state.error}
            onRetry={refresh}
            onOpenToken={() => {
              setTokenSheetOpen(true)
            }}
          />
        </Panel>
      ) : null}

      {state.phase === "ready" ? (
        <div className="flex flex-col gap-4">
          <UsageSection usage={state.data.usage} />

          <PanelGroup>
            <ResilienceSection data={state.data.resilience} />
            <TraceSection
              recent={state.data.usage.recent}
              fetchedAt={state.fetchedAt}
            />
          </PanelGroup>

          <MetricsSection text={state.data.metrics} />
        </div>
      ) : null}
    </div>
  )
}

/** 加载骨架：形状照着真实布局走（KPI 四格 + 两块表格），
    这样数据到达时不会整页跳一下。 */
function OpsLoading() {
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <Panel title="用量与成本">
        <div className="flex flex-col gap-3">
          <StateLoadingKpi />
          <StateLoading rows={4} />
          <StateLoading rows={3} />
        </div>
      </Panel>
      <PanelGroup>
        <Panel title="熔断与并发">
          <StateLoading rows={3} />
        </Panel>
        <Panel title="日志追踪">
          <StateLoading rows={3} />
        </Panel>
      </PanelGroup>
      <Panel title="运行指标">
        <StateLoading rows={5} />
      </Panel>
    </div>
  )
}
