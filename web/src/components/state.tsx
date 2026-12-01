/**
 * 三个状态组件：空 / 加载 / 错误；每个数据区都用它们，手写必然漏掉其中一两个。
 * 共同底线：**都在区域内**渲染，绝不整页替换成一个大 spinner（等待时用户会失去所有上下文）。
 * 空态用 `EmptyState` 那套（不用虚线边框：会让「还没有数据」看起来像坏掉的区域），错误态淡红底、无边框。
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
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError } from "@/lib/api"
import { cn } from "cn"

// ---------------------------------------------------------------------------
// 空态
// ---------------------------------------------------------------------------

type StateEmptyProps = {
  title: string
  description?: string
  icon?: React.ReactNode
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
    <div
      className={cn(
        "flex flex-col items-center gap-4 px-6 py-12 text-center",
        className
      )}
    >
      {/* 图标块：size-11 圆角方块 + 极淡前景底。
          assistant-ui 的空态里没有边框，靠这一点点底色把图标托起来。 */}
      <div className="flex size-11 items-center justify-center rounded-2xl bg-foreground/[0.05] text-muted-foreground [&_svg]:size-5 dark:bg-foreground/[0.06]">
        {icon ?? <FileTextIcon />}
      </div>
      <div className="flex flex-col gap-1">
        <h3 className="font-medium text-[13.5px] tracking-tight">{title}</h3>
        {description ? (
          <p className="max-w-sm text-muted-foreground text-xs leading-relaxed">
            {description}
          </p>
        ) : null}
      </div>
      {action ? <div className="flex items-center gap-2">{action}</div> : null}
    </div>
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

/** 骨架屏：默认形状是「若干等高行」，与真实布局同高，加载完成时不会跳一下。 */
export function StateLoading({
  rows = 3,
  rowClassName,
  className,
}: StateLoadingProps) {
  return (
    <div className={cn("flex flex-col gap-2", className)} aria-busy="true">
      {Array.from({ length: rows }).map((_, index) => (
        <Skeleton key={index} className={cn("h-9 w-full rounded-xl", rowClassName)} />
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
          <Skeleton className="h-2.5 w-14 rounded-md" />
          <Skeleton className="h-6 w-24 rounded-lg" />
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 错误态
// ---------------------------------------------------------------------------

/**
 * 按错误码选图标与下一步：401 去填 token、断网重试、内部错误只给 request_id。
 * 三种情况给同一句「加载失败」等于把用户丢在原地。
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
      // 重试无用：provider 已经没了（设置页删掉或上游下架），必须让用户换模型而不是一直重试。
      return {
        icon: <CircleAlertIcon />,
        title: "所选模型不可用",
        hint: "提供商可能已被删除，换一个模型。",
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
      role="alert"
      className={cn(
        // assistant-ui ErrorState 的做法：淡红底 + 无边框 + rounded-2xl。
        "flex flex-col gap-3 rounded-2xl bg-red-500/[0.06] px-4 py-3 dark:bg-red-500/10",
        className
      )}
    >
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5 shrink-0 text-red-600 [&_svg]:size-4 dark:text-red-400">
          {info.icon}
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="font-medium text-[13px] text-red-600 dark:text-red-400">
            {info.title}
          </span>
          <span className="text-[12px] text-red-600/60 break-words dark:text-red-400/60">
            {info.hint}
          </span>
          {/* 只有内部错误才需要 request id：其余错误原因已经写清楚了，
              再堆一串 id 只是噪音。 */}
          {error.isOpaqueFailure && error.requestId ? (
            <span className="font-mono text-[11px] text-red-600/50 break-all dark:text-red-400/50">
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
