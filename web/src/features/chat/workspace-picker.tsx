/**
 * 输入框左下角的工作目录选择器（W8-F2 第二轮：两个动作，不用手打路径）。
 *
 * 这一版把原来的"输入框里贴绝对路径"整个删掉了。理由是用户提的那句话：
 * 让人手打路径这件事本身就是设计错误 —— Windows 上 `E:\\learn` 与
 * `e:/learn` 与 `E:\\learn\\` 都能用，但用户不知道哪个对；macOS/Linux 上更
 * 容易把 `~` 当成会被展开的东西。既然这是一个**跑在用户本机的应用**，
 * 它完全有能力做两件浏览器做不到的事：
 *
 * 1. **新建工作区**：在程序数据目录的 `workspaces/` 下建一个目录，一问名字
 *    就完事，不需要任何路径知识。
 * 2. **打开本地文件夹**：由后端弹系统原生的资源管理器风格对话框。浏览器
 *    永远拿不到文件夹的绝对路径（`webkitdirectory` 只给相对路径、
 *    `showDirectoryPicker` 给的是句柄），所以这条路**只能**走后端。
 *
 * 两个动作都是"点了就有结果"，没有第三种状态（既没有输入框待填，也没有
 * 保存按钮要记得点）。
 *
 * **只在任务档出现**（`chat-page.tsx` 里按 `mode === "task"` 渲染）。对话档
 * 不调用任何工具，把这个入口摆在那里会让人以为这次提问能读文件；而且它
 * 占的是输入框下方最显眼的位置，比一句解释更有说服力。
 *
 * 关于「打开本地文件夹」的等待：这个请求会一直挂到用户关掉对话框，期间
 * 按钮显示"等待选择…"。不做乐观更新 —— 用户取消时必须什么都没发生。
 *
 * 数据直接从 `useAppState()` 取（不再走 `features/settings/use-working-directory`）：
 * 那个薄封装存在的理由是给三个使用点统一形状，现在设置页和侧栏都各走各的，
 * 只剩这里一个使用点，多一层就只是多一层。
 *
 * 样式上（DESIGN.md）：触发器是一枚 `size="sm"` 的药丸 ghost 按钮，图标 14px、
 * 文字 12.5px —— 它和输入框底部同处一行，比正文小半档才不跟消息正文抢注意力。
 * 失效状态走红色（`text-red-600 dark:text-red-400`），不用琥珀色：这套设计里
 * 琥珀色全域禁用。菜单内容的 `rounded-2xl border-border/60 p-1.5`、菜单项的
 * `rounded-xl text-[13px]` 全由 `ui/dropdown-menu.tsx` 提供，这里只补宽度与
 * 内边距对齐，不重复描一遍基件已经写好的东西。
 * 路径用 `truncate` 而不是 `break-all`：绝对路径动辄七八十字符，换行会把
 * 菜单撑成一段散文；截断后鼠标悬停还能从 `title` 读到全路径。
 */

import { useState } from "react"
import {
  ChevronDownIcon,
  FolderIcon,
  FolderOpenIcon,
  FolderPlusIcon,
  FolderXIcon,
  LoaderCircleIcon,
} from "lucide-react"
import { toast } from "sonner"
import { cn } from "cn"

import { field, mono } from "@/components/assistant-ui/elements/surfaces"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  ApiError,
  createWorkspace,
  pickWorkingDirectory,
  type WorkingDirectoryResponse,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

/** 取路径最后一段作为按钮上的名字。`/` 与 `\\` 都要处理（Windows 用户）。 */
function basename(path: string): string {
  const parts = path.split(/[\\\\/]+/).filter((part) => part.length > 0)
  return parts.length > 0 ? parts[parts.length - 1] : path
}

export function WorkspacePicker({ className }: { className?: string }) {
  const { workspace: state, applyWorkspace: apply } = useAppState()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState<"create" | "pick" | null>(null)
  const [naming, setNaming] = useState(false)
  const [draft, setDraft] = useState("")
  const [error, setError] = useState<string | null>(null)

  const failed = state.phase === "error"
  const current = state.phase === "ready" ? state.data : null
  const path = current?.working_directory ?? null
  const broken =
    failed || Boolean(current?.problem) || current?.state === "missing"

  const label =
    state.phase === "loading"
      ? "读取中"
      : failed
        ? "工作目录未知"
        : current?.problem
          ? "设置有问题"
          : current?.state === "missing"
            ? "目录失效"
            : path
              ? basename(path)
              : "未设置"

  const Icon = broken ? FolderXIcon : path ? FolderIcon : FolderOpenIcon

  /** 把写接口的结果落地；两个动作共用。 */
  function settle(data: WorkingDirectoryResponse | null, message: string) {
    if (data === null) {
      // 用户取消了。什么都不改，也不提示 —— 他刚刚主动关掉那个窗口，
      // 再弹一句"已取消"是在复述他刚做的事。
      return
    }
    apply(data)
    toast.success(message)
  }

  function reset() {
    setNaming(false)
    setDraft("")
    setError(null)
    setBusy(null)
  }

  async function handleCreate() {
    const name = draft.trim()
    if (name.length === 0) {
      setError("先给工作区起个名字。")
      return
    }
    setBusy("create")
    setError(null)
    try {
      settle(await createWorkspace(name), `工作区「${name}」已创建并使用`)
      setOpen(false)
    } catch (caught) {
      // 错误留在表单里（不关下拉），用户改个名字就能重试。
      setError(
        caught instanceof ApiError ? caught.displayMessage : "创建失败，请重试。"
      )
    } finally {
      setBusy(null)
    }
  }

  async function handlePick() {
    setBusy("pick")
    setError(null)
    try {
      settle(await pickWorkingDirectory(), "工作目录已更新，文件工具已开启")
      setOpen(false)
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.displayMessage
          : "打开选择窗口失败。"
      )
    } finally {
      setBusy(null)
    }
  }

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(next) => {
        // 等待对话框期间不许关；关掉下拉但对话框还开着，用户会不知道
        // 自己还要去处理哪个窗口。
        if (busy === "pick") {
          return
        }
        setOpen(next)
        if (!next) {
          reset()
        }
      }}
    >
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className={cn(
            "font-normal text-[12.5px]",
            broken
              ? "text-red-600 dark:text-red-400"
              : "text-muted-foreground hover:text-foreground",
            className
          )}
          title={path ?? undefined}
        >
          <Icon className="size-3.5" />
          <span className="max-w-[220px] truncate">{label}</span>
          <ChevronDownIcon className="size-3 opacity-70" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-80">
        <DropdownMenuLabel className="flex items-center gap-1.5 px-2 text-[11px]">
          <FolderIcon className="size-4 opacity-70" />
          工作目录
          <span
            className={cn(
              "ml-auto font-normal",
              broken
                ? "text-red-600 dark:text-red-400"
                : "text-muted-foreground/70"
            )}
          >
            {path && !broken ? "已设置" : broken ? "需要处理" : "未设置"}
          </span>
        </DropdownMenuLabel>

        <div className="px-2 pb-1.5">
          <p className="text-[11px] text-muted-foreground leading-relaxed">
            模型只能读写这个目录里的文件。设置之后会多出三个工具：
            <span className={mono}> list_directory</span>、
            <span className={mono}> read_file</span>、
            <span className={mono}> search_files</span>、
            <span className={mono}> search_content</span>。
          </p>
          {path ? (
            <p
              className={cn(
                "mt-1.5 truncate rounded-lg px-1.5 py-0.5",
                mono,
                field
              )}
              title={path}
            >
              {path}
            </p>
          ) : null}
        </div>

        <DropdownMenuSeparator className="bg-border/60" />

        {naming ? (
          <div className="space-y-2 px-2 pt-1 pb-1">
            <Label htmlFor="workspace-name">工作区名字</Label>
            <Input
              id="workspace-name"
              autoFocus
              value={draft}
              placeholder="例如 笔记、demo-project"
              disabled={busy !== null}
              onChange={(event) => {
                setDraft(event.target.value)
                setError(null)
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault()
                  void handleCreate()
                }
              }}
            />
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              会建在应用数据目录的 workspaces/ 下，不需要填路径。
            </p>
            {error ? (
              <p className="text-[11px] text-red-600 leading-relaxed dark:text-red-400">
                {error}
              </p>
            ) : null}
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                disabled={busy !== null}
                onClick={() => void handleCreate()}
              >
                {busy === "create" ? (
                  <LoaderCircleIcon className="size-3.5 animate-spin" />
                ) : null}
                创建
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={busy !== null}
                onClick={reset}
              >
                取消
              </Button>
            </div>
          </div>
        ) : (
          <>
            <DropdownMenuItem
              disabled={busy !== null}
              onSelect={(event) => {
                // 不让菜单关：还要在这个下拉里填名字。
                event.preventDefault()
                setNaming(true)
                setError(null)
              }}
            >
              <FolderPlusIcon />
              新建工作区
            </DropdownMenuItem>
            <DropdownMenuItem
              disabled={busy !== null}
              onSelect={(event) => {
                event.preventDefault()
                void handlePick()
              }}
            >
              {busy === "pick" ? (
                <LoaderCircleIcon className="animate-spin" />
              ) : (
                <FolderOpenIcon />
              )}
              {busy === "pick" ? "等待选择…" : "打开本地文件夹"}
            </DropdownMenuItem>
            {error ? (
              <p className="px-2 py-1 text-[11px] text-red-600 leading-relaxed dark:text-red-400">
                {error}
              </p>
            ) : null}
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
