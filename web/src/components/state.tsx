/**
 * 三个状态组件：空 / 加载 / 错误。
 *
 * 为什么强制每个数据区都用它们，而不是各页各写：
 * 交接文档 §7.3 要求"每个数据区域都有三态"，手写必然漏掉其中一两个，
 * 最后表现成"这个页面转圈、那个页面白屏、第三个页面不报错但没数据"。
 *
 * 三者的共同底线：**都在区域内**渲染，绝不整页替换成一个大 spinner ——
 * 整页 spinner 会让用户在等待时失去所有上下文（看不到自己在哪个页面、
 * 也点不了别的按钮）。
 */

import {
  CircleAlertIcon,
  FileTextIcon,
  KeyRoundIcon,
  RefreshCwIcon,
  ServerCrashIcon,
  WifiOffIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError } from "@/lib/api"
import { cn } from "cn"

// ---------------------------------------------------------------------------
// 空态
// ---------------------------------------------------------------------------

type StateEmptyProps = {
  title: string
  description?: string
  icon?: React.ComponentProps<typeof EmptyMedia>["children"]
  /** 一个动作，通常是"上传第一个文档"这种下一步。 */
  action?: React.ReactNode
  className?: string
}

export function StateEmpty({
  title,
  description,
  icon,
  action,
  className,
}: StateEmptyProps) {
  return (
    <Empty className={cn("border", className)}>
      <EmptyHeader>
        <EmptyMedia variant="icon">
          {icon ?? <FileTextIcon />}
        </EmptyMedia>
        <EmptyTitle>{title}</EmptyTitle>
        {description ? (
          <EmptyDescription>{description}</EmptyDescription>
        ) : null}
      </EmptyHeader>
      {action ? <EmptyContent>{action}</EmptyContent> : null}
    </Empty>
  )
}

// ---------------------------------------------------------------------------
// 加载态
// ---------------------------------------------------------------------------

type StateLoadingProps = {
  /** 骨架行数。默认按真实列表的常见高度取 3。 */
  rows?: number
  /** 行高：表格行更矮，卡片更高。 */
  rowClassName?: string
  className?: string
}

/**
 * 骨架屏。默认形状是"若干等高行"，因为这套 UI 里绝大多数区域是表或列表。
 * 保持与真实布局同高，加载完成时不会跳一下。
 */
export function StateLoading({
  rows = 3,
  rowClassName,
  className,
}: StateLoadingProps) {
  return (
    <div className={cn("flex flex-col gap-2", className)} aria-busy="true">
      {Array.from({ length: rows }).map((_, index) => (
        <Skeleton
          key={index}
          className={cn("h-9 w-full", rowClassName)}
        />
      ))}
    </div>
  )
}

/** KPI 一行四块的骨架。 */
export function StateLoadingKpi({ className }: { className?: string }) {
  return (
    <div
      className={cn("grid grid-cols-2 gap-3 lg:grid-cols-4", className)}
      aria-busy="true"
    >
      {Array.from({ length: 4 }).map((_, index) => (
        <div key={index} className="flex flex-col gap-2">
          <Skeleton className="h-3 w-14" />
          <Skeleton className="h-7 w-24" />
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 错误态
// ---------------------------------------------------------------------------

/**
 * 按错误码选图标和下一步动作。
 *
 * 这些分支不是装饰：401 要引导去填 token，断网要引导重试，
 * 内部错误只该显示 request_id 让用户去查日志 —— 三种情况给同一句
 * "加载失败"等于把用户丢在原地。
 */
function describeError(error: ApiError): {
  icon: React.ReactNode
  title: string
  hint: string
  canRetry: boolean
  needsToken: boolean
} {
  switch (error.code) {
    case "unauthorized":
      return {
        icon: <KeyRoundIcon />,
        title: "需要访问令牌",
        hint: "请先在左下角填入令牌。",
        canRetry: true,
        needsToken: true,
      }
    case "network_error":
      return {
        icon: <WifiOffIcon />,
        title: "无法连接到服务",
        hint: "请确认服务已启动后重试。",
        canRetry: true,
        needsToken: false,
      }
    case "internal_error":
    case "config_error":
      return {
        icon: <ServerCrashIcon />,
        title: error.displayMessage,
        hint: "已记录，稍后重试。",
        canRetry: true,
        needsToken: false,
      }
    case "provider_timeout":
    case "provider_connection":
    case "provider_error":
    case "provider_server_error":
      return {
        icon: <ServerCrashIcon />,
        title: "模型调用失败",
        hint: "请稍后重试。",
        canRetry: true,
        needsToken: false,
      }
    case "unknown_model":
      // 重试无用：模型名指向的 provider 已经没了（设置页删掉了，或上游下架）。
      // 必须告诉用户「去换模型」，而不是「稍后重试」——后者会让他一直重试。
      return {
        icon: <CircleAlertIcon />,
        title: "所选模型不可用",
        hint: "这个模型所属的提供商可能已被删除，请在输入框下方换一个模型。",
        canRetry: false,
        needsToken: false,
      }
    default:
      return {
        icon: <CircleAlertIcon />,
        title: "请求失败",
        hint: "请稍后重试。",
        canRetry: true,
        needsToken: false,
      }
  }
}

type StateErrorProps = {
  error: ApiError
  /** 重试回调；不传则不显示按钮。 */
  onRetry?: () => void
  /** 点击"去填 token"；只在 401 时显示。 */
  onOpenToken?: () => void
  className?: string
}

export function StateError({
  error,
  onRetry,
  onOpenToken,
  className,
}: StateErrorProps) {
  const info = describeError(error)

  return (
    <div
      className={cn(
        "flex flex-col gap-3 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-3",
        className
      )}
    >
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5 shrink-0 text-destructive [&_svg]:size-4">
          {info.icon}
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-medium text-sm">{info.title}</span>
          <span className="text-muted-foreground text-xs break-words">
            {info.hint}
          </span>
          {/* 只有内部错误才需要 request id：其余错误原因已经写清楚了，
              再堆一串 id 只是噪音。 */}
          {error.isOpaqueFailure && error.requestId ? (
            <span className="text-muted-foreground font-mono text-xs break-all">
              {error.requestId}
            </span>
          ) : null}
        </div>
      </div>

      {info.canRetry && (onRetry || (info.needsToken && onOpenToken)) ? (
        <div className="flex flex-wrap items-center gap-2">
          {info.needsToken && onOpenToken ? (
            <Button size="sm" onClick={onOpenToken}>
              <KeyRoundIcon />
              填写令牌
            </Button>
          ) : null}
          {onRetry ? (
            <Button variant="outline" size="sm" onClick={onRetry}>
              <RefreshCwIcon />
              重试
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
