/**
 * 工作目录选择器（仅任务档）：新建工作区 / 打开本地文件夹；浏览器拿不到绝对路径，只能走后端对话框。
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

  /** 落地写接口结果；`null` 表示用户取消，什么都不改也不提示。 */
  function settle(data: WorkingDirectoryResponse | null, message: string) {
    if (data === null) {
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
        // 等对话框期间不许关：关掉下拉但对话框还开着，用户会不知道要处理哪个窗口。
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
            模型只能读写这个目录里的文件。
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
              建在 workspaces/ 下。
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
