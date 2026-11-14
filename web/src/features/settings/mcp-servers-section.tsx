/**
 * 设置抽屉 ·「MCP 服务器」页。
 *
 * MCP（Model Context Protocol）服务器就是「别人写好的一套工具，接进来让模型用」。
 * 这一页只做四件事：看列表 / 加一台 / 改一台 / 删一台，外加「试连一次」。
 *
 * ## 为什么这一页比"模型提供商"复杂
 *
 * 提供商只要 `base_url` + 密钥 + 模型名，字段固定，一眼能看懂。MCP 服务器有两种
 * transport，字段完全不同：
 *
 * - `stdio`：本地起一个子进程（`npx -y @modelcontextprotocol/server-filesystem /tmp`），
 *   需要 `command` + `args` + `env`。**这条路径能在用户机器上执行任意命令**，
 *   所以界面上必须把「它会跑什么」原样写出来，而不是缩成一行命令名。
 * - `http`：连一个远程地址，需要 `url`。**不能填 command / args / env** ——
 *   填了也不会生效（不发子进程），静默忽略比报错糟糕得多，所以后端直接 422。
 *
 * 于是表单按 transport 切换字段组，而不是把所有字段平铺出来配一排"这一项
 * 只在某模式有效"的灰字说明。
 *
 * ## 密钥只写不读
 *
 * 与提供商同一条底线：后端 GET 只回 `env_keys` 与 `env_hints`（末四位）。
 * 编辑时密钥框显示「已保存（…a1b2）」，留空提交 = 不改，要清空必须显式点
 * 「清空已保存的密钥」。没有「查看 / 复制」，因为后端根本回不出明文。
 *
 * ## 为什么"试连一次"是独立按钮而不是自动探测
 *
 * 自动探测意味着"打开设置页 = 拉起 N 个 node 子进程"。用户只是来改个别的东西，
 * 却要等十几秒，而且 `npx -y` 在冷缓存时会去某个 registry 拉包。所以这一动作
 * 必须由用户点，按钮上也写清楚它在干什么、最长要等多久。
 */

import { useState } from "react"
import {
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDotIcon,
  LoaderCircleIcon,
  PencilIcon,
  PlugZapIcon,
  PlusIcon,
  TerminalIcon,
  Trash2Icon,
} from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Textarea } from "@/components/ui/textarea"
import { useMcpServers } from "@/features/settings/use-mcp-servers"
import {
  field,
  live,
  mono,
  ShimmerLabel,
} from "@/components/assistant-ui/elements/surfaces"
import {
  ApiError,
  probeMcpServer,
  type McpKind,
  type McpProbeResponse,
  type McpServerInput,
  type McpServerPublic,
  type McpTransport,
} from "@/lib/api"
import { cn } from "cn"

type FormMode = { kind: "create" } | { kind: "edit"; server: McpServerPublic }

const TRANSPORT_LABEL: Record<McpTransport, string> = {
  stdio: "本地进程（stdio）",
  http: "远程地址（HTTP）",
}

const KIND_LABEL: Record<McpKind, string> = {
  read: "只读",
  write: "会改东西",
  dangerous: "危险",
}

/** 表单字段标签：比正文小半档、比 muted 亮一点的次级前景。 */
/** 字号/字重交给 `label.tsx`（13px + font-medium），这里只退一档颜色。 */
const formLabel = "text-foreground/80"

/** 列表行：平铺 + 3% 前景悬停，不再每行一个边框方块。 */
const rowClass =
  "flex flex-col gap-1.5 px-3.5 py-2.5 transition-colors hover:bg-foreground/[0.03] motion-reduce:transition-none"

/**
 * 行内徽标。与 `providers-section.tsx` 里的同名组件保持同一形状与字号，
 * 这样设置抽屉的两页看起来是同一套东西。
 */
function Chip({
  tone = "neutral",
  className,
  title,
  children,
}: {
  tone?: "neutral" | "success" | "danger" | "live"
  className?: string
  title?: string
  children: React.ReactNode
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 shrink-0 items-center gap-1 rounded-full px-2 text-[11px] leading-none font-medium tabular-nums",
        tone === "neutral" && "bg-foreground/[0.06] text-muted-foreground",
        tone === "success" && "bg-emerald-500/[0.08] text-emerald-500",
        tone === "danger" && "bg-red-500/[0.06] text-red-600 dark:text-red-400",
        tone === "live" && cn(live, "bg-blue-500/[0.08]"),
        className
      )}
    >
      {children}
    </span>
  )
}

export function McpServersSection() {
  const { state, refresh, busyId, create, update, remove } = useMcpServers()
  const [mode, setMode] = useState<FormMode | null>(null)

  if (state.phase === "loading") {
    return <StateLoading rows={3} />
  }
  if (state.phase === "error") {
    return <StateError error={state.error} onRetry={refresh} />
  }

  const { servers, problems, transports, kinds, max_servers, config_path } =
    state.data

  return (
    <div className="flex flex-col gap-4">
      <p className="text-muted-foreground text-xs leading-relaxed">
        MCP 服务器是{" "}
        <span className="text-foreground">别人做好的一套工具</span>
        ，接进来之后模型会自动发现并调用它们。工具名带{" "}
        <code className={cn(mono, "rounded bg-foreground/[0.06] px-1 py-0.5")}>
          mcp__&lt;服务器&gt;__
        </code>{" "}
        前缀，所以两台服务器有同名工具也不会打架。
      </p>

      {problems.length > 0 ? (
        <div className="flex flex-col gap-1 rounded-xl bg-red-500/[0.06] px-3 py-2.5">
          <span className="flex items-center gap-1.5 text-xs font-medium text-red-600 dark:text-red-400">
            <CircleAlertIcon className="size-3.5" />
            配置文件有问题（这几条被跳过了）
          </span>
          {problems.map((problem) => (
            <span
              key={problem}
              className={cn(mono, "break-all text-red-600/80 dark:text-red-400/80")}
            >
              {problem}
            </span>
          ))}
        </div>
      ) : null}

      {servers.length === 0 ? (
        <p className="rounded-xl bg-foreground/[0.04] px-3 py-6 text-center text-muted-foreground text-xs dark:bg-foreground/[0.06]">
          还没有接入 MCP 服务器
        </p>
      ) : (
        /* 一层列表：行与行之间只有 `divide-y`，不再给整张列表套一圈边框 ——
           边框会把列表变成"抽屉里的一张卡"，而抽屉自己就是那层表面。 */
        <ul className="flex flex-col divide-y divide-border/60">
          {servers.map((server) => (
            <McpServerRow
              key={server.id}
              server={server}
              editing={mode?.kind === "edit" && mode.server.id === server.id}
              busy={busyId === server.id}
              onEdit={() => {
                setMode({ kind: "edit", server })
              }}
              onDeleted={() => {
                setMode(null)
              }}
              onRemove={() => remove(server.id)}
            />
          ))}
        </ul>
      )}

      {mode === null ? (
        <Button
          variant="ghost"
          size="sm"
          className="self-start text-muted-foreground"
          disabled={servers.length >= max_servers || busyId !== null}
          onClick={() => {
            setMode({ kind: "create" })
          }}
        >
          <PlusIcon />
          接入一台服务器
        </Button>
      ) : (
        <McpServerForm
          key={mode.kind === "edit" ? mode.server.id : "__create__"}
          mode={mode}
          transports={transports}
          kinds={kinds}
          busy={busyId === (mode.kind === "edit" ? mode.server.id : "__create__")}
          onCancel={() => {
            setMode(null)
          }}
          onSubmit={async (input) => {
            const ok =
              mode.kind === "edit"
                ? await update(mode.server.id, input)
                : await create(input as McpServerInput & { id: string })
            if (ok) {
              setMode(null)
            }
            return ok
          }}
        />
      )}

      <Separator className="bg-border/60" />

      <div className="flex flex-col gap-1">
        <span className="text-[11px] text-muted-foreground/70">
          配置文件（想手改的话）：{" "}
          <code className={cn(mono, "break-all text-muted-foreground")}>
            {config_path}
          </code>
        </span>
        <span className="text-[11px] text-muted-foreground/70">
          上限 {max_servers} 台。改动立刻生效，不需要重启应用。
        </span>
      </div>
    </div>
  )
}

/** 一行：状态徽标 + 命令/地址 + 试连 / 编辑 / 删除。 */
function McpServerRow({
  server,
  editing,
  busy,
  onEdit,
  onDeleted,
  onRemove,
}: {
  server: McpServerPublic
  editing: boolean
  busy: boolean
  onEdit: () => void
  onDeleted: () => void
  onRemove: () => Promise<boolean>
}) {
  const [confirming, setConfirming] = useState(false)
  const [probing, setProbing] = useState(false)
  const [probe, setProbe] = useState<McpProbeResponse | null>(null)

  const diagnostic = server.diagnostic
  const connected = diagnostic?.connected ?? false

  const commandLine =
    server.transport === "stdio"
      ? [server.command, ...server.args].join(" ")
      : server.url

  async function handleProbe() {
    setProbing(true)
    setProbe(null)
    try {
      const result = await probeMcpServer(server.id)
      setProbe(result)
    } catch (error) {
      // 走到这里说明请求本身失败了（404/网络），不是"连不上服务器"。
      // 后者是 `ok: false` 的正常返回，不该走异常。
      setProbe({
        ok: false,
        tools: [],
        error:
          error instanceof ApiError ? error.displayMessage : "无法连接到后端服务",
        detail: null,
      })
    } finally {
      setProbing(false)
    }
  }

  async function handleDelete() {
    const ok = await onRemove()
    if (ok) {
      onDeleted()
    }
  }

  return (
    <li
      className={cn(
        rowClass,
        // 正在编辑的那一行用左侧 ink 竖条标记，不加边框 —— 与提供商那一页一致。
        editing && "bg-foreground/[0.04] shadow-[inset_2px_0_0] shadow-foreground"
      )}
    >
      <div className="flex items-center gap-2">
        {server.transport === "stdio" ? (
          <TerminalIcon className="size-3.5 shrink-0 text-muted-foreground" />
        ) : (
          <PlugZapIcon className="size-3.5 shrink-0 text-muted-foreground" />
        )}
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="truncate text-[13px] font-medium">
              {server.label}
            </span>
            <span className={cn(mono, "shrink-0 text-muted-foreground")}>
              {server.id}
            </span>
            {server.enabled ? null : (
              <Chip className="shrink-0">已停用</Chip>
            )}
          </div>
          <span
            className={cn(mono, "truncate text-muted-foreground/70")}
            title={commandLine}
          >
            {commandLine}
          </span>
        </div>

        {confirming ? (
          <div className="flex shrink-0 items-center gap-1">
            <Button
              size="xs"
              className="bg-red-500/[0.08] text-red-600 hover:bg-red-500/[0.14] dark:text-red-400"
              disabled={busy}
              onClick={() => void handleDelete()}
            >
              {busy ? <LoaderCircleIcon className="animate-spin" /> : null}
              确定删除
            </Button>
            <Button
              variant="ghost"
              size="xs"
              className="text-muted-foreground"
              disabled={busy}
              onClick={() => {
                setConfirming(false)
              }}
            >
              取消
            </Button>
          </div>
        ) : (
          <div className="flex shrink-0 items-center gap-0.5">
            <Button
              variant="ghost"
              size="icon-xs"
              className="text-muted-foreground"
              aria-label={`试连 ${server.label}`}
              title="试连一次，看看能发现哪些工具"
              disabled={probing || !server.enabled}
              onClick={() => void handleProbe()}
            >
              {probing ? (
                <LoaderCircleIcon className="animate-spin" />
              ) : (
                <PlugZapIcon />
              )}
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              className="text-muted-foreground"
              aria-label={`编辑 ${server.label}`}
              title="编辑"
              disabled={editing}
              onClick={onEdit}
            >
              <PencilIcon />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              className="text-muted-foreground"
              aria-label={`删除 ${server.label}`}
              title="删除"
              onClick={() => {
                setConfirming(true)
              }}
            >
              <Trash2Icon />
            </Button>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {connected ? (
          <Chip tone="success">
            <CircleCheckIcon className="size-3" />
            {`已连接 · ${diagnostic?.tool_count ?? 0} 个工具`}
          </Chip>
        ) : server.enabled ? (
          <Chip tone="live">
            <CircleDotIcon className="size-3" />
            <ShimmerLabel>未连接</ShimmerLabel>
          </Chip>
        ) : (
          <Chip>
            <CircleDotIcon className="size-3" />
            已停用
          </Chip>
        )}
        <Chip>{TRANSPORT_LABEL[server.transport]}</Chip>
        {server.kind === "read" ? null : (
          <Chip tone={server.kind === "dangerous" ? "danger" : "neutral"}>
            {KIND_LABEL[server.kind]}
          </Chip>
        )}
        {server.has_env ? (
          <Chip>{server.env_keys.length} 个环境变量</Chip>
        ) : null}
        <Chip>{server.timeout_s} 秒超时</Chip>
      </div>

      {/* 运行时的连接错误：这是用户最需要看到的东西（"我配了怎么没反应"），
          所以放在行内，不折叠。 */}
      {server.enabled && diagnostic && !connected ? (
        <p className="text-[11px] leading-relaxed break-words text-red-600 dark:text-red-400">
          连不上：{diagnostic.error ?? "原因不明"}
          {diagnostic.detail ? `（${diagnostic.detail}）` : ""}
        </p>
      ) : null}

      {probe ? (
        <div
          className={cn(
            "flex flex-col gap-1 rounded-xl px-2.5 py-2",
            probe.ok ? "bg-emerald-500/[0.06]" : "bg-red-500/[0.06]"
          )}
        >
          {probe.ok ? (
            <>
              <span className="flex items-center gap-1.5 text-[11px] font-medium text-emerald-500">
                <CircleCheckIcon className="size-3" />
                连上了，发现 {probe.tools.length} 个工具
              </span>
              <span className={cn(mono, "break-all text-muted-foreground")}>
                {probe.tools.join("、")}
              </span>
            </>
          ) : (
            <>
              <span className="flex items-center gap-1.5 text-[11px] font-medium text-red-600 dark:text-red-400">
                <CircleAlertIcon className="size-3" />
                {probe.error ?? "连不上"}
              </span>
              {probe.detail ? (
                <span
                  className={cn(
                    mono,
                    "break-all whitespace-pre-wrap text-muted-foreground"
                  )}
                >
                  {probe.detail}
                </span>
              ) : null}
            </>
          )}
        </div>
      ) : null}
    </li>
  )
}

/** 新建 / 编辑表单。按 transport 切换字段组。 */
function McpServerForm({
  mode,
  transports,
  kinds,
  busy,
  onCancel,
  onSubmit,
}: {
  mode: FormMode
  transports: McpTransport[]
  kinds: McpKind[]
  busy: boolean
  onCancel: () => void
  onSubmit: (input: McpServerInput) => Promise<boolean>
}) {
  const editing = mode.kind === "edit" ? mode.server : null

  const [id, setId] = useState(editing?.id ?? "")
  const [label, setLabel] = useState(editing?.label ?? "")
  // 默认 stdio 而不是 `transports[0]`：后端把支持的连接方式排序后返回
  // （`["http", "stdio"]`），直接取第一个会默认成 HTTP，而绝大多数现成 MCP
  // 服务器是 `npx xxx` 这类本地进程。默认成 HTTP 会把命令/参数整组字段藏起来，
  // 用户照着占位符填 `npx` 却发现没有输入框。
  const [transport, setTransport] = useState<McpTransport>(
    editing?.transport ?? (transports.includes("stdio") ? "stdio" : "http")
  )
  const [command, setCommand] = useState(editing?.command ?? "")
  const [argsText, setArgsText] = useState((editing?.args ?? []).join("\n"))
  const [url, setUrl] = useState(editing?.url ?? "")
  const [kind, setKind] = useState<McpKind>(editing?.kind ?? "read")
  const [enabled, setEnabled] = useState(editing?.enabled ?? true)
  // 空 = 不改密钥。已有密钥时显示一句"已保存（…a1b2）"，清空要点专门的按钮。
  const [envText, setEnvText] = useState("")
  const [clearEnv, setClearEnv] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const trimmedId = id.trim()
  const args = argsText
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0)

  const hasSavedEnv = editing !== null && editing.has_env

  /** `KEY=VALUE` 每行一条。值里允许有 `=`（只按第一个切）。 */
  function parseEnv(text: string): Record<string, string> {
    const result: Record<string, string> = {}
    for (const raw of text.split("\n")) {
      const line = raw.trim()
      if (line.length === 0 || line.startsWith("#")) {
        continue
      }
      const index = line.indexOf("=")
      if (index <= 0) {
        throw new Error(`这一行缺少等号：${line}`)
      }
      const key = line.slice(0, index).trim()
      const value = line.slice(index + 1).trim()
      if (key.length === 0) {
        throw new Error(`这一行缺少变量名：${line}`)
      }
      result[key] = value
    }
    return result
  }

  const canSave =
    trimmedId.length > 0 &&
    !busy &&
    (transport === "stdio" ? command.trim().length > 0 : url.trim().length > 0)

  async function handleSubmit() {
    setError(null)
    const input: McpServerInput = {
      label: label.trim(),
      transport,
      kind,
      enabled,
    }

    if (editing === null) {
      input.id = trimmedId
    }

    if (transport === "stdio") {
      input.command = command.trim()
      input.args = args
      // 三态：填了就替换；显式清空就传 {}；都没动就不传（保留原密钥）。
      if (envText.trim().length > 0) {
        try {
          input.env = parseEnv(envText)
        } catch (parseError) {
          setError(
            parseError instanceof Error ? parseError.message : "环境变量格式不对"
          )
          return
        }
      } else if (clearEnv) {
        input.env = {}
      }
    }

    if (transport === "http") {
      input.url = url.trim()
    }

    await onSubmit(input)
  }

  return (
    <div className={cn(field, "flex flex-col gap-4 rounded-xl p-3.5")}>
      <FieldGroup className="gap-4">
        <div className="grid grid-cols-2 gap-2">
          <Field>
            <FieldLabel htmlFor="mcp-id" className={formLabel}>
              标识
            </FieldLabel>
            <Input
              id="mcp-id"
              value={id}
              onChange={(event) => {
                setId(event.target.value)
              }}
              placeholder="filesystem"
              disabled={editing !== null}
              autoComplete="off"
              spellCheck={false}
              className="font-mono text-[13px]"
            />
            <FieldDescription className="text-xs leading-relaxed">
              {editing !== null
                ? "标识建好之后不能改（工具名带着它）。"
                : "小写字母开头，只能用字母、数字、连字符。"}
            </FieldDescription>
          </Field>

          <Field>
            <FieldLabel htmlFor="mcp-label" className={formLabel}>
              显示名
            </FieldLabel>
            <Input
              id="mcp-label"
              value={label}
              onChange={(event) => {
                setLabel(event.target.value)
              }}
              placeholder="本地文件"
              autoComplete="off"
            />
            <FieldDescription className="text-xs leading-relaxed">
              留空就用标识。
            </FieldDescription>
          </Field>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <Field>
            <FieldLabel htmlFor="mcp-transport" className={formLabel}>
              连接方式
            </FieldLabel>
            <Select
              value={transport}
              onValueChange={(next) => {
                setTransport(next === "http" ? "http" : "stdio")
              }}
              disabled={editing !== null}
            >
              <SelectTrigger id="mcp-transport" className="w-full text-[13px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {transports.map((item) => (
                  <SelectItem key={item} value={item}>
                    {TRANSPORT_LABEL[item]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FieldDescription className="text-xs leading-relaxed">
              {editing !== null
                ? "连接方式不能改，想换就删了重建。"
                : "本地进程适合 `npx` 那类命令行服务器。"}
            </FieldDescription>
          </Field>

          <Field>
            <FieldLabel htmlFor="mcp-kind" className={formLabel}>
              风险等级
            </FieldLabel>
            <Select
              value={kind}
              onValueChange={(next) => {
                if (next === "read" || next === "write" || next === "dangerous") {
                  setKind(next)
                }
              }}
            >
              <SelectTrigger id="mcp-kind" className="w-full text-[13px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {kinds.map((item) => (
                  <SelectItem key={item} value={item}>
                    {KIND_LABEL[item]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FieldDescription className="text-xs leading-relaxed">
              只标用途，不改变执行方式（写类工具仍要单独审批）。
            </FieldDescription>
          </Field>
        </div>

        {transport === "stdio" ? (
          <>
            <Field>
              <FieldLabel htmlFor="mcp-command" className={formLabel}>
                命令
              </FieldLabel>
              <Input
                id="mcp-command"
                value={command}
                onChange={(event) => {
                  setCommand(event.target.value)
                }}
                placeholder="npx"
                autoComplete="off"
                spellCheck={false}
                className="font-mono text-[13px]"
              />
              <FieldDescription className="text-xs leading-relaxed">
                会直接在这个机器上执行。不要填来路不明的命令。
              </FieldDescription>
            </Field>

            <Field>
              <FieldLabel htmlFor="mcp-args" className={formLabel}>
                参数（一行一个）
              </FieldLabel>
              <Textarea
                id="mcp-args"
                value={argsText}
                onChange={(event) => {
                  setArgsText(event.target.value)
                }}
                rows={3}
                placeholder={"-y\n@modelcontextprotocol/server-filesystem\n/tmp"}
                spellCheck={false}
                className="min-h-16 resize-y font-mono text-[11px]"
              />
              <FieldDescription className="text-xs leading-relaxed">
                每个参数单独一行，不会被按空格再切一次（路径里有空格也不会散）。
              </FieldDescription>
            </Field>

            <Field>
              <FieldLabel htmlFor="mcp-env" className={formLabel}>
                环境变量（一行一个 KEY=VALUE）
              </FieldLabel>
              <Textarea
                id="mcp-env"
                value={envText}
                onChange={(event) => {
                  setEnvText(event.target.value)
                  setClearEnv(false)
                }}
                rows={2}
                placeholder={hasSavedEnv ? "留空 = 不改已保存的密钥" : "TAVILY_API_KEY=..."}
                spellCheck={false}
                className="min-h-14 resize-y font-mono text-[11px]"
              />
              <FieldDescription className="text-xs leading-relaxed">
                密钥只写不读，保存后只回显末四位。
              </FieldDescription>
              {hasSavedEnv ? (
                <div className="flex items-center gap-2">
                  <span className="text-[11px] text-muted-foreground">
                    已保存：
                    {editing.env_hints
                      ? Object.entries(editing.env_hints)
                          .map(([key, hint]) => `${key}=${hint}`)
                          .join("、")
                      : `${editing.env_keys.length} 个`}
                  </span>
                  <Button
                    variant="ghost"
                    size="xs"
                    className="text-muted-foreground"
                    onClick={() => {
                      setEnvText("")
                      setClearEnv(true)
                    }}
                    disabled={clearEnv}
                  >
                    <Trash2Icon />
                    {clearEnv ? "保存后清空" : "清空已保存的密钥"}
                  </Button>
                </div>
              ) : null}
            </Field>
          </>
        ) : (
          <Field>
            <FieldLabel htmlFor="mcp-url" className={formLabel}>
              地址
            </FieldLabel>
            <Input
              id="mcp-url"
              value={url}
              onChange={(event) => {
                setUrl(event.target.value)
              }}
              placeholder="https://example.com/mcp"
              autoComplete="off"
              spellCheck={false}
              className="font-mono text-[13px]"
            />
            <FieldDescription className="text-xs leading-relaxed">
              远程 HTTP 端点。地址里的密钥参数会打码显示。
            </FieldDescription>
          </Field>
        )}

        <Field orientation="horizontal">
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            onClick={() => {
              setEnabled((current) => !current)
            }}
          >
            {enabled ? "已启用" : "已停用"}
          </Button>
          <FieldDescription className="text-xs leading-relaxed">
            停用后不连接、不注册工具，配置仍然保留。
          </FieldDescription>
        </Field>

        {error !== null ? <FieldError>{error}</FieldError> : null}
      </FieldGroup>

      <div className="flex items-center justify-end gap-2">
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          disabled={busy}
          onClick={onCancel}
        >
          取消
        </Button>
        <Button
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          disabled={!canSave}
          onClick={() => void handleSubmit()}
        >
          {busy ? <LoaderCircleIcon className="animate-spin" /> : null}
          {editing === null ? "接入" : "保存"}
        </Button>
      </div>
    </div>
  )
}
