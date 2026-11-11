/**
 * Agent 的工具调用轨迹：收起时一行摘要，展开看每步的入参与结果。
 *
 * 为什么是折叠而不是平铺：一条回答可能调五六个工具，其中四个是中间步骤
 * （查工单、查设备、算一次中间值），用户真正要看的是结论。全平铺会把
 * 三行正文淹在三十行 JSON 里 —— 参考产品（LobeChat / ChatGPT）也是这个
 * 处理方式：过程可查，但不占版面。
 *
 * 收起时那一行必须**信息量足够**：工具名 + 次数 + 总耗时 + 是否被护栏截断。
 * 只写「使用了工具」等于让用户点开才能判断这次调用靠不靠谱，那这行就没有
 * 存在的价值了。
 *
 * 只导出组件，不导出 hook / 常量：本仓 oxlint 开了
 * `react-refresh/only-export-components`，一个文件同时导出组件与非组件会
 * 新增 warning（基线 6 条全在第三方文件里，多一条就是回归）。
 */

import { ChevronDownIcon } from "lucide-react"

import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { cn } from "cn"
import { formatInt, formatMs } from "@/lib/format"
import type { AgentStopReason } from "@/lib/api"
import type { ToolStep } from "@/features/chat/use-chat"

/**
 * 护栏终止原因 → 人话。
 *
 * `final` 之外的两个都意味着**回答是被截断的**，必须显式说出来。不说的话，
 * 用户会把「跑到第 6 步被迫收尾的答案」当成完整答案，而它可能漏了一半的
 * 取证 —— 这比直接报错更危险，因为它看起来是成功的。
 */
const STOP_REASON_TEXT: Record<AgentStopReason, string> = {
  final: "",
  max_steps: "已达步数上限，回答可能不完整",
  token_budget: "已达 token 预算，回答可能不完整",
}

/**
 * 单次工具耗时。
 *
 * `formatMs` 会把 0.16ms round 成 `0 ms`，看上去像「没测到」。工具是本地函数
 * 调用，亚毫秒是常态（实测 `calculate` 就是 0.16ms），所以这里单独说
 * `< 1 ms`。整轮耗时仍走 `formatMs` —— 那里不可能小于 1ms。
 */
function formatToolMs(value: number): string {
  if (value > 0 && value < 1) {
    return "< 1 ms"
  }
  return formatMs(value)
}

/** 收起时那一行摘要。 */
function summarize(steps: ToolStep[], stopReason?: AgentStopReason): string {
  if (steps.length === 0) {
    return "未调用工具"
  }
  // 工具名去重后按首次出现顺序排列：同一个工具连续调两次只算一个名字，
  // 但次数照实说 —— 用户关心的是「查了几次」，不是「用了几个不同工具」。
  const names: string[] = []
  for (const step of steps) {
    if (!names.includes(step.toolName)) {
      names.push(step.toolName)
    }
  }
  const totalMs = steps.reduce((sum, step) => sum + step.durationMs, 0)
  const blocked = steps.filter((step) => step.blocked).length
  const failed = steps.filter((step) => step.settled && !step.ok && !step.blocked).length

  const parts = [`已调用 ${formatInt(steps.length)} 个工具`]
  if (parts[0] !== undefined) {
    parts[0] = `${parts[0]}（${names.join("、")}）`
  }
  parts.push(`耗时 ${formatToolMs(totalMs)}`)
  if (failed > 0) {
    parts.push(`${formatInt(failed)} 个失败`)
  }
  if (blocked > 0) {
    // 被拦下的重复调用不是失败：工具根本没执行。单独说，否则用户会以为
    // 工具报错了。
    parts.push(`${formatInt(blocked)} 次重复被拦`)
  }
  const hint = stopReason ? STOP_REASON_TEXT[stopReason] : ""
  if (hint) {
    parts.push(hint)
  }
  return parts.join(" · ")
}

/** 单个工具调用的展开内容：入参 JSON + 返回值预览。 */
function StepDetail({ step }: { step: ToolStep }) {
  // 结果可能很长（检索返回的文档片段、工单列表）。折叠区本身就是"按需查看"，
  // 但仍要限高 —— 一条 4000 字的工具结果会把后面的所有消息推出屏幕。
  const preview = step.content.length > 1200 ? `${step.content.slice(0, 1200)}…` : step.content

  return (
    <div className="flex flex-col gap-1 border-border/60 border-l-2 pl-2.5">
      <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
        <span className="font-mono font-medium">{step.toolName}</span>
        <span className="text-muted-foreground tabular-nums">
          第 {step.step} 步 · {formatToolMs(step.durationMs)}
        </span>
        {step.blocked ? (
          <span className="text-amber-600 dark:text-amber-500">重复调用已拦截</span>
        ) : step.settled && !step.ok ? (
          <span className="text-destructive">失败</span>
        ) : null}
      </div>
      <pre className="overflow-x-auto rounded-md bg-muted/50 px-2 py-1.5 font-mono text-[11px] text-muted-foreground">
        {step.arguments || "{}"}
      </pre>
      {step.error ? (
        <p className="whitespace-pre-wrap break-words text-destructive text-xs">
          {step.error}
        </p>
      ) : preview ? (
        <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words rounded-md bg-muted/30 px-2 py-1.5 text-[11px] text-muted-foreground">
          {preview}
        </pre>
      ) : (
        <p className="text-muted-foreground text-xs">等待结果…</p>
      )}
    </div>
  )
}

/**
 * 工具轨迹折叠区。
 *
 * `defaultOpen={false}`：默认收起。理由是这一行位置在助手正文**上方**
 * （过程发生在答案之前，顺序上更自然），而正文才是用户要读的东西；
 * 默认展开会把每条回答都往下推几十行。
 */
export function ToolSteps({
  steps,
  stopReason,
}: {
  steps: ToolStep[]
  stopReason?: AgentStopReason
}) {
  if (steps.length === 0) {
    return null
  }

  const truncated = stopReason === "max_steps" || stopReason === "token_budget"

  return (
    <Collapsible className="group/steps flex flex-col gap-1.5">
      <CollapsibleTrigger
        className={cn(
          "inline-flex w-fit items-center gap-1 text-xs transition-colors",
          truncated ? "text-amber-600 dark:text-amber-500" : "text-muted-foreground",
          "hover:text-foreground"
        )}
      >
        <ChevronDownIcon className="size-3 transition-transform group-data-[state=open]/steps:rotate-180" />
        {summarize(steps, stopReason)}
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 pt-1">
        {steps.map((step) => (
          // `toolCallId` 是后端给的唯一 id（`call_00_...`），比索引稳：
          // 轨迹会随着流式一帧帧追加，用索引当 key 会让 React 复用错节点。
          <StepDetail key={step.toolCallId} step={step} />
        ))}
      </CollapsibleContent>
    </Collapsible>
  )
}
