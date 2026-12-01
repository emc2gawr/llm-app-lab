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
 * ## 文件操作要单独渲染（W8-F4）
 *
 * 七个内置文件工具的入参不是「几个标量」，而是 `{"path": "notes/a.md",
 * "content": "<几百字正文>"}` 这种。原样铺成 JSON 有两个问题：
 *
 * 1. 最关键的那个字段（改的是**哪个文件**）埋在一堆转义字符里，扫不出来。
 *    而「模型动了什么」正是用户展开轨迹时唯一想确认的事。
 * 2. `content` / `new_string` 动辄几百字，JSON 里的人话被 `\\n` 切成一条长串，
 *    既读不出改了什么，也看不出改了多大。
 *
 * 所以文件工具走一张专门的卡片：图标 + 人话动作 + 路径（等宽字体突出）
 * + 一行关键细节（模式 / 大小 / 旧哈希），正文改动给多行预览。非文件工具
 * （计算器、知识库检索、MCP 工具）仍然是原样 JSON —— 对它们来说 JSON 就是
 * 最准确的表达，硬套模板反而会丢字段。
 *
 * ## 外观（重构后）
 *
 * 卡面照 demo `chat-thread` 里那张工具步骤卡：
 * `rounded-2xl border border-border/60 bg-background dark:bg-popover`，
 * 宽度跟随对话列（列可拖，见 `use-chat-column-width.ts`）。
 * - 收起态是**一整条可点的纸面**，左边 chevron、中间摘要、右边等宽计数器
 *   （`3/4` / `3 done` / `1 failed`）再跟一个状态图标（转圈 / 对勾 / 叉）。
 *   原来是裸的一行文字，在浅色背景上几乎看不出它可点；
 * - 展开后每步是**一行**「状态图标 + 等宽工具名 + 目标路径（截断）+ 耗时」，
 *   细节（入参 JSON / 文件改动预览 / 返回值）缩进挂在那一行下面 ——
 *   视觉上是一条轨迹而不是一堆卡片；
 * - 三种状态只用车轮色：**运行中 = 蓝**（`live`）、**完成 = 绿**、
 *   **失败/拦截 = 红**。琥珀色整套退役（DESIGN.md 规则 5），原来的
 *   `text-amber-600 dark:text-amber-500` 两处都归到红色那一档 ——
 *   "被护栏截断"和"重复调用被拦"本来就不是正常路径。
 *
 * 只导出组件，不导出 hook / 常量：本仓 oxlint 开了
 * `react-refresh/only-export-components`，一个文件同时导出组件与非组件会
 * 新增 warning（基线 6 条全在第三方文件里，多一条就是回归）。
 */

import { Fragment, useState } from "react"

import {
  BrainIcon,
  CheckIcon,
  ChevronRightIcon,
  FilePenIcon,
  FilePlusIcon,
  FileTextIcon,
  FolderTreeIcon,
  ListChecksIcon,
  Loader2Icon,
  SearchCheckIcon,
  SearchIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react"
import type { LucideIcon } from "lucide-react"

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  collapsePanel,
  field,
  live,
  mono,
  ShimmerLabel,
} from "@/components/assistant-ui/elements/surfaces"
import { cn } from "cn"
import { formatInt, formatMs } from "@/lib/format"
import { TodoStatusMark } from "@/features/chat/todo-panel"
import type {
  AgentApprovalOutcome,
  AgentStopReason,
  AgentTodoItem,
} from "@/lib/api"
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
 * 七个内置文件工具的展示信息。
 *
 * 名字必须和 `src/lab/agent/tools.py` 里注册的一致 —— 对不上会静默退化成
 * 原始 JSON 卡片（不影响可用性，但用户就看不到这份整理了）。
 */
const FILE_TOOLS: Record<
  string,
  { verb: string; icon: LucideIcon; target: "file" | "directory" }
> = {
  write_file: { verb: "写入文件", icon: FilePlusIcon, target: "file" },
  edit_file: { verb: "修改文件", icon: FilePenIcon, target: "file" },
  delete_file: { verb: "删除文件", icon: Trash2Icon, target: "file" },
  read_file: { verb: "读取文件", icon: FileTextIcon, target: "file" },
  list_directory: { verb: "列出目录", icon: FolderTreeIcon, target: "directory" },
  search_files: { verb: "搜索文件", icon: SearchIcon, target: "directory" },
  search_content: { verb: "搜索内容", icon: SearchCheckIcon, target: "file" },
}

/**
 * 审批结局 → 人话。
 *
 * 必须和「失败」分开：`ok === false` 有六七种原因，其中只有这几种是用户
 * 自己做过的决定。混在一起说成「失败」，用户会去翻参数是不是写错了；
 * 而真正该看的是「我刚才点的是拒绝」。`allowed-once` 不算异常，所以不显示。
 */
const APPROVAL_TEXT: Record<
  Exclude<AgentApprovalOutcome, "allowed-once">,
  { label: string; tone: "muted" | "warn" }
> = {
  rejected: { label: "你拒绝了", tone: "warn" },
  cancelled: { label: "审批被取消", tone: "muted" },
  unavailable: { label: "审批超时", tone: "warn" },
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

/**
 * 把模型给的参数 JSON 解析成对象。解析失败返回 `null`。
 *
 * 模型偶尔会带注释或尾逗号（`json-repair` 在服务端能兜住大部分，但这里
 * 只是展示层），所以失败不是错误 —— 上层退回原始 JSON 展示。
 */
function parseArguments(raw: string): Record<string, unknown> | null {
  if (!raw.trim()) {
    return null
  }
  try {
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    return null
  }
}

/** 从参数里取字符串字段，空 / 类型不对都返回空串。 */
function readText(args: Record<string, unknown>, key: string): string {
  const value = args[key]
  return typeof value === "string" ? value : ""
}

/** 从参数里取数字字段，缺失或类型不对返回 `null`。 */
function readCount(args: Record<string, unknown>, key: string): number | null {
  const value = args[key]
  return typeof value === "number" && Number.isFinite(value) ? value : null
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
  const denied = steps.filter(
    (step) =>
      step.approval === "rejected" ||
      step.approval === "cancelled" ||
      step.approval === "unavailable"
  ).length

  const parts = [`已调用 ${formatInt(steps.length)} 个工具`]
  if (parts[0] !== undefined) {
    parts[0] = `${parts[0]}（${names.join("、")}）`
  }
  parts.push(`耗时 ${formatToolMs(totalMs)}`)
  if (denied > 0) {
    // 审批没放行的调用也是 `ok === false`，但它不是「工具坏了」。
    // 单列出来，否则摘要里会显示成一次莫名其妙的失败。
    parts.push(`${formatInt(denied)} 个未获批准`)
  }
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

/** 状态徽标：护栏拦截 / 审批结局 / 失败，三者取其一。 */
function statusLabel(step: ToolStep): { text: string; tone: "muted" | "warn" | "bad" } | null {
  if (step.blocked) {
    return { text: "重复调用已拦截", tone: "warn" }
  }
  if (step.approval && step.approval !== "allowed-once") {
    const entry = APPROVAL_TEXT[step.approval]
    return { text: entry.label, tone: entry.tone === "warn" ? "bad" : "muted" }
  }
  if (step.settled && !step.ok) {
    return { text: "失败", tone: "bad" }
  }
  return null
}

/**
 * 一步的状态 → 一个图标格。照 assistant-ui `ToolGroup` 的词汇：
 * 转圈 = 还在跑（蓝）、叉 = 失败/被拦（红）、对勾 = 完成（绿）。
 */
function StepMark({ step }: { step: ToolStep }) {
  // 还没结束就是"运行中"。`settled` 由 use-chat 在收到 tool_result 时置位。
  if (!step.settled) {
    return (
      <Loader2Icon className={cn("size-3.5 shrink-0 animate-spin motion-reduce:animate-none", live)} />
    )
  }
  const status = statusLabel(step)
  if (status && status.tone !== "muted") {
    return <XIcon className="size-3.5 shrink-0 text-red-600 dark:text-red-400" />
  }
  return <CheckIcon className="size-3.5 shrink-0 text-emerald-500" />
}
/** 多行正文预览：保留换行，限高，超出部分明说还有多少没显示。 */
function TextPreview({ text, limit }: { text: string; limit: number }) {
  const clipped = text.length > limit
  return (
    <pre
      className={cn(
        field,
        mono,
        "max-h-48 overflow-y-auto rounded-xl px-3.5 py-2.5 whitespace-pre-wrap break-words leading-relaxed text-muted-foreground"
      )}
    >
      {clipped ? text.slice(0, limit) : text}
      {clipped ? `\\n…（共 ${formatInt(text.length)} 字，只显示前 ${formatInt(limit)} 字）` : ""}
    </pre>
  )
}

/**
 * 文件工具的参数卡片。
 *
 * 三行结构：路径（突出）/ 关键细节（模式、大小、哈希）/ 正文改动预览。
 * 顺序按「用户最想先确认什么」排 —— 先看动的是哪个文件，再看怎么动的。
 */
function FileCall({ step, args }: { step: ToolStep; args: Record<string, unknown> }) {
  const info = FILE_TOOLS[step.toolName]
  if (!info) {
    return null
  }
  const Icon = info.icon
  const path = readText(args, "path") || (info.target === "directory" ? "." : "")
  const details: string[] = []

  if (step.toolName === "write_file") {
    const mode = readText(args, "mode") || "create"
    details.push(mode === "overwrite" ? "整份覆盖" : "新建")
    const content = readText(args, "content")
    if (content) {
      details.push(`${formatInt(content.length)} 字`)
    }
    const expected = readText(args, "expected_hash")
    if (expected) {
      // 带上哈希说明这次覆盖是在「读过这一版」的前提下做的，不是瞎盖。
      details.push(`依据 sha256 ${expected}`)
    }
  } else if (step.toolName === "edit_file") {
    if (args.replace_all === true) {
      details.push("全部替换")
    }
  } else if (step.toolName === "read_file") {
    const offset = readCount(args, "offset")
    const limit = readCount(args, "limit")
    if (offset !== null || limit !== null) {
      details.push(`从第 ${formatInt(offset ?? 1)} 行起${limit !== null ? `，最多 ${formatInt(limit)} 行` : ""}`)
    }
  } else if (step.toolName === "search_files") {
    const pattern = readText(args, "pattern")
    if (pattern) {
      details.push(`模式 ${pattern}`)
    }
    const max = readCount(args, "max_results")
    if (max !== null) {
      details.push(`最多 ${formatInt(max)} 个`)
    }
  } else if (step.toolName === "search_content") {
    const pattern = readText(args, "pattern")
    if (pattern) {
      // 加反引号：正则里的 * . [ ] 混在正文里看不清边界。
      details.push(`正则 \`${pattern}\``)
    }
    const glob = readText(args, "glob")
    if (glob) {
      details.push(`只看 ${glob}`)
    }
    const max = readCount(args, "max_results")
    if (max !== null) {
      details.push(`最多 ${formatInt(max)} 处`)
    }
  } else if (step.toolName === "list_directory") {
    const depth = readCount(args, "depth")
    if (depth !== null) {
      details.push(`深度 ${formatInt(depth)}`)
    }
  }

  const oldText = readText(args, "old_string")
  const newText = readText(args, "new_string")
  const content = readText(args, "content")

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Icon className="text-muted-foreground size-3.5 shrink-0" />
        <span className="text-[13px] font-medium">{info.verb}</span>
        {path ? (
          <span className={cn(mono, "break-all text-foreground/70")}>{path}</span>
        ) : null}
      </div>
      {details.length > 0 ? (
        <div className="text-muted-foreground flex flex-wrap gap-x-3 gap-y-0.5 text-[11px]">
          {details.map((item) => (
            <span key={item}>{item}</span>
          ))}
        </div>
      ) : null}
      {oldText || newText ? (
        <div className="flex flex-col gap-1.5">
          {oldText ? (
            <div className="flex flex-col gap-1">
              <span className="text-muted-foreground text-[11px]">替换掉</span>
              <TextPreview text={oldText} limit={400} />
            </div>
          ) : null}
          {newText ? (
            <div className="flex flex-col gap-1">
              <span className="text-muted-foreground text-[11px]">换成</span>
              <TextPreview text={newText} limit={400} />
            </div>
          ) : null}
        </div>
      ) : content ? (
        <div className="flex flex-col gap-1">
          <span className="text-muted-foreground text-[11px]">写入内容</span>
          <TextPreview text={content} limit={800} />
        </div>
      ) : null}
    </div>
  )
}

/**
 * 一步的名字后面跟什么 —— 照 demo 那行的 `font-mono text-[11px] text-muted-foreground`。
 *
 * 文件工具取 `path`，其余工具取第一个字符串参数（检索工具是 `query`、工单是
 * `ticket_id`）。取不到就返回空串，让那一格消失而不是留一个空 `span`
 * （空 `span` 仍然吃 `gap-2`，会在标题后面留一段说不清的空隙）。
 */
function stepTarget(args: Record<string, unknown> | null): string {
  if (!args) {
    return ""
  }
  const path = readText(args, "path")
  if (path) {
    return path
  }
  for (const value of Object.values(args)) {
    if (typeof value === "string" && value.trim()) {
      return value.length > 80 ? `${value.slice(0, 80)}…` : value
    }
  }
  return ""
}

/**
 * `todo_write` 的参数卡片。
 *
 * 不显示模型给的原始 JSON：那串东西里唯一的语义就是"清单长什么样"，而清单
 * 恰好有更好的画法（状态点 + 一行一条）。原始 JSON 只会让人去数括号。
 */
function TodoCall({ todos }: { todos: AgentTodoItem[] }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <ListChecksIcon className="text-muted-foreground size-3.5 shrink-0" />
        <span className="text-[13px] font-medium">更新待办</span>
        <span className="text-muted-foreground text-[11px]">{todos.length} 项</span>
      </div>
      <ul className="flex flex-col gap-1">
        {todos.map((item) => (
          <li
            key={item.content}
            className="flex min-w-0 items-center gap-2 text-[12px]"
          >
            <TodoStatusMark status={item.status} />
            <span
              className={cn(
                "min-w-0 truncate",
                item.status === "completed"
                  ? "text-muted-foreground"
                  : "text-foreground/80"
              )}
            >
              {item.content}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/**
 * 一步之前的思考链（推理模型才有）。
 *
 * 为什么单列一行而不是塞进工具行：思考是「我打算这么做」的理由，工具行是
 * 「我真的这么做了」。把它们混在一行里，读的人分不清哪句是模型的想法、
 * 哪句是事实。
 *
 * **不编号、不计步数**：步数是工具调用的数量（`StepStarted` 决定），思考只是
 * 附着在工具前面的一段话。所以这里也不显示「第 N 步」。
 *
 * 默认只露三行：思考动辄上千字，全展开会把真正的答案推出屏幕 —— 那正是
 * 「工具调用全部展开」被抱怨的原因；点一下可以看全文。
 */
function ThoughtRow({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="px-3.5 py-2">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        title={open ? "收起思考" : "展开思考"}
        className="hover:bg-foreground/[0.02] flex w-full items-start gap-2 rounded-md text-start transition-colors motion-reduce:transition-none"
      >
        <BrainIcon className="text-muted-foreground/50 mt-[2px] size-3 shrink-0" />
        <span
          className={cn(
            "text-muted-foreground min-w-0 flex-1 break-words text-[11px] leading-relaxed whitespace-pre-wrap",
            open ? "" : "line-clamp-3"
          )}
        >
          {text}
        </span>
      </button>
    </div>
  )
}

/** 单个工具调用的展开内容：入参（文件工具走卡片）+ 返回值预览。 */
function StepRow({
  step,
  open,
  onOpenChange,
}: {
  step: ToolStep
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  // 结果可能很长（检索返回的文档片段、工单列表）。折叠区本身就是"按需查看"，
  // 但仍要限高 —— 一条 4000 字的工具结果会把后面的所有消息推出屏幕。
  const preview = step.content.length > 1200 ? `${step.content.slice(0, 1200)}…` : step.content
  const args = parseArguments(step.arguments)
  const isFileTool = step.toolName in FILE_TOOLS
  // 清单卡片已经把内容画出来了，再贴一遍渲染好的正文是同一件事说两遍。
  const hasTodoCard = step.todos.length > 0
  const status = statusLabel(step)
  const target = stepTarget(args)

  return (
    <Collapsible
      open={open}
      onOpenChange={onOpenChange}
      className="group/step flex flex-col"
    >
      {/* 一行摘要：chevron + 状态图标 + 等宽工具名 + 目标（截断）+ 右侧耗时。
          点整行展开细节 —— 和对话里其它折叠块（思考过程、轨迹组）一致。 */}
      <CollapsibleTrigger className="hover:bg-foreground/[0.03] flex w-full items-center gap-2 px-3.5 py-2 text-start transition-colors motion-reduce:transition-none">
        <ChevronRightIcon className="text-muted-foreground/60 size-3 shrink-0 transition-transform duration-200 group-data-[state=open]/step:rotate-90 motion-reduce:transition-none" />
        <StepMark step={step} />
        <span className="font-mono text-[11px] tracking-tight">{step.toolName}</span>
        {target ? (
          <span className="text-muted-foreground min-w-0 flex-1 truncate font-mono text-[11px] tracking-tight">
            {target}
          </span>
        ) : (
          <span className="min-w-0 flex-1" />
        )}
        {status ? (
          <span
            className={cn(
              "shrink-0 text-[11px]",
              status.tone === "bad"
                ? "text-red-600 dark:text-red-400"
                : status.tone === "warn"
                  ? "text-red-600/80 dark:text-red-400/80"
                  : "text-muted-foreground"
            )}
          >
            {status.text}
          </span>
        ) : null}
        <span className="text-muted-foreground/70 shrink-0 font-mono text-[11px] tabular-nums">
          第 {step.step} 步 · {formatToolMs(step.durationMs)}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent
        className={cn(collapsePanel, "border-t border-border/60 outline-none")}
      >
        {/* 细节区：左缩进到工具名右侧（`pl-[3.25rem]` = chevron 12px + 图标
            14px + 两个 gap + 行内距），让"细节属于上面那一行"在视觉上成立。 */}
        <div className="flex flex-col gap-2 pr-3.5 pb-2.5 pl-[3.25rem]">
          {isFileTool && args ? (
            <FileCall step={step} args={args} />
          ) : hasTodoCard ? (
            <TodoCall todos={step.todos} />
          ) : (
            <pre
              className={cn(
                field,
                mono,
                "overflow-x-auto rounded-xl px-3.5 py-2.5 text-muted-foreground"
              )}
            >
              {step.arguments || "{}"}
            </pre>
          )}
          {step.error ? (
            <p className="whitespace-pre-wrap break-words text-red-600 text-xs dark:text-red-400">
              {step.error}
            </p>
          ) : hasTodoCard ? null : preview ? (
            <pre
              className={cn(
                field,
                mono,
                "max-h-48 overflow-y-auto rounded-xl px-3.5 py-2.5 whitespace-pre-wrap break-words leading-relaxed text-muted-foreground"
              )}
            >
              {preview}
            </pre>
          ) : (
            <p className="text-muted-foreground flex items-center gap-1.5 text-xs">
              <ShimmerLabel active className="relative inline-block leading-none">
                等待结果…
              </ShimmerLabel>
            </p>
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

/**
 * 工具轨迹折叠区。
 *
 * `defaultOpen={false}`：默认收起。理由是这一行位置在助手正文**上方**
 * （过程发生在答案之前，顺序上更自然），而正文才是用户要读的东西；
 * 默认展开会把每条回答都往下推几十行。
 *
 * 收起态是一整条纸面（可点区域 = 整行），因为它现在是一个"卡片"而不是
 * 一行文字：点到哪都该展开。
 */
export function ToolSteps({
  steps,
  stopReason,
}: {
  steps: ToolStep[]
  stopReason?: AgentStopReason
}) {
  // 每一步的展开状态：用户点过就以用户为准；没点过时「还在跑的那一步」
  // 自动展开，跑完自动收起 —— 否则一次十来步的任务会默认摊开十几屏。
  const [toggled, setToggled] = useState<Record<string, boolean>>({})

  if (steps.length === 0) {
    return null
  }

  const truncated = stopReason === "max_steps" || stopReason === "token_budget"
  // 还在跑的那一步决定头部观感：有一步没结束就是"运行中"（蓝色转圈 +
  // 摘要 shimmer），否则按有没有失败/被拦给红或绿。
  const runningCount = steps.filter((step) => !step.settled).length
  const running = runningCount > 0
  const badCount = steps.filter((step) => {
    if (!step.settled) {
      return false
    }
    return step.blocked || !step.ok
  }).length
  // 运行中显示「已完成/总数」；跑完就只剩右边的图标（红叉或绿勾）——
  // 摘要行里已经写了「· 1 个失败」，别再挂一个英文 `1 failed` 说两遍。
  const counter = `${steps.length - runningCount}/${steps.length}`

  return (
    // 卡面照 demo 的工具步骤卡：`rounded-2xl border border-border/60
    // bg-background dark:bg-popover`。
    // 宽度**跟随对话列**（`w-full`）。原来写死 `max-w-[34rem]`（544px），
    // 理由是「过程比正文窄一档」—— 但对话列本身可拖（480–1440px），写死上限
    // 之后就变成：把列拖宽，正文变宽而卡片一动不动，看起来像渲染坏了。
    // 区分「过程」和「答案」现在靠边框、底色和等宽字体，不靠宽度。
    <Collapsible className="group/steps flex w-full flex-col overflow-hidden rounded-2xl border border-border/60 bg-background dark:bg-popover">
      <CollapsibleTrigger className="hover:bg-foreground/[0.03] flex items-center gap-2 px-3.5 py-2.5 text-start transition-colors motion-reduce:transition-none">
        <ChevronRightIcon className="text-muted-foreground size-3.5 shrink-0 transition-transform duration-200 group-data-[state=open]/steps:rotate-90 motion-reduce:transition-none" />
        <ShimmerLabel
          active={running}
          className={cn(
            "relative inline-block min-w-0 flex-1 truncate text-[13px]",
            truncated ? "text-red-600 dark:text-red-400" : "text-foreground/80"
          )}
        >
          {summarize(steps, stopReason)}
        </ShimmerLabel>
        {running ? (
          <span className={cn(mono, "text-muted-foreground shrink-0 tabular-nums")}>
            {counter}
          </span>
        ) : null}
        {running ? (
          <Loader2Icon className={cn("size-3.5 shrink-0 animate-spin motion-reduce:animate-none", live)} />
        ) : badCount > 0 ? (
          <XIcon className="size-3.5 shrink-0 text-red-600 dark:text-red-400" />
        ) : (
          <CheckIcon className="size-3.5 shrink-0 text-emerald-500" />
        )}
      </CollapsibleTrigger>
      <CollapsibleContent
        className={cn(
          collapsePanel,
          "flex flex-col divide-y divide-border/60 border-t border-border/60 outline-none"
        )}
      >
        {steps.map((step) => (
          // `toolCallId` 是后端给的唯一 id（`call_00_...`），比索引稳：
          // 轨迹会随着流式一帧帧追加，用索引当 key 会让 React 复用错节点。
          <Fragment key={step.toolCallId}>
            {step.reasoning ? <ThoughtRow text={step.reasoning} /> : null}
            <StepRow
              step={step}
              open={toggled[step.toolCallId] ?? !step.settled}
              onOpenChange={(next) => {
                setToggled((prev) => ({ ...prev, [step.toolCallId]: next }))
              }}
            />
          </Fragment>
        ))}
      </CollapsibleContent>
    </Collapsible>
  )
}
