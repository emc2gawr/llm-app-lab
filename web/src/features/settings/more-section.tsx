/**
 * 「更多」分区：通往网关管理台（`/console/`）的入口。
 *
 * 为什么放在设置弹窗里而不是侧栏：控制台是**第二个前端**，不是聊天的第七个页面。
 * 侧栏塞一条「管理台」会把两条产品线混在同一列导航里（聊天页的侧栏讲的是"这次对话
 * 用什么工具"，管理台的侧栏讲的是"这个网关现在怎么样"）；而设置弹窗本来就是
 * 「这台机器/这个服务的配置面」，多一个跨前端入口在这里语义自洽。
 *
 * 决策记录：C1（令牌沿用 `API_TOKEN`，不做登录页）+ R1（开发期控制台跑 5174 的
 * 独立 Vite 入口，生产由后端 `/console/` 提供）—— 所以这里必须按 `import.meta.env.DEV`
 * 分两种地址，写死一个都会在另一种环境里 404。
 */

import { CopyIcon, ExternalLinkIcon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  SettingsGroup,
  SettingsNote,
  SettingsPageHeader,
  SettingsRow,
  SettingsStack,
} from "@/features/settings/settings-chrome"
import { useAppState } from "@/lib/app-state"

/**
 * 控制台地址。
 *
 * - 生产/安装版：后端把 `dist-console` 挂在 `/console/`，与聊天页同源；
 * - 开发期：控制台是 `vite.console.config.ts` 的独立进程（5174，入口 `console.html`），
 *   聊天页是 5173。两者不同源，所以必须带上端口与 `.html`。
 *
 * 用 `window.location.hostname` 而不是写 `127.0.0.1`：用户在 WSL / 局域网 / 端口转发
 * 下访问时，主机名不一定是 localhost，写死会把控制台指到"他自己那台机器"上。
 */
const CONSOLE_URL = import.meta.env.DEV
  ? `http://${window.location.hostname}:5174/console.html`
  : `${window.location.origin}/console/`

export function MoreSection() {
  const { health, authRequired } = useAppState()
  const backendVersion = health.phase === "ok" ? health.payload.version : null

  async function copyUrl() {
    try {
      await navigator.clipboard.writeText(CONSOLE_URL)
      toast.success("地址已复制")
    } catch {
      // 非 https / 拒绝授权时 clipboard 会抛：退化成让用户手动选中。
      toast.error("复制失败，请手动选中地址")
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <SettingsStack>
        <SettingsPageHeader title="更多" />

        <SettingsGroup
          title="网关管理台"
          description="独立于聊天页的第二个前端：渠道、模型、日志、账单、审计与系统设置。P0 阶段七页都是骨架，数据在 P1 接入。"
        >
          <SettingsRow
            label="地址"
            description={
              import.meta.env.DEV
                ? "开发期是 5174 的独立 Vite 入口（聊天页跑在 5173）。"
                : "安装版由后端挂在 /console/，与聊天页同源。"
            }
          >
            <div className="flex min-w-0 items-center gap-2">
              <span className="truncate font-mono text-muted-foreground text-xs">
                {CONSOLE_URL}
              </span>
              <Button
                className="shrink-0 text-muted-foreground"
                onClick={() => {
                  void copyUrl()
                }}
                size="icon-sm"
                type="button"
                variant="ghost"
                aria-label="复制地址"
              >
                <CopyIcon />
              </Button>
            </div>
          </SettingsRow>

          <SettingsRow
            label="打开"
            description="新开一个标签页，当前对话不会丢。"
          >
            <Button
              className="bg-foreground text-background hover:bg-foreground/90"
              onClick={() => {
                // `noopener`：新页拿不到 window.opener，避免它反手操控聊天页。
                window.open(CONSOLE_URL, "_blank", "noopener")
              }}
              size="sm"
              type="button"
            >
              <ExternalLinkIcon />
              在新窗口打开
            </Button>
          </SettingsRow>
        </SettingsGroup>

        <SettingsGroup
          title="后端"
          description="这一节只读，用来确认控制台要连的是哪个服务、需不需要令牌。"
        >
          <SettingsRow label="版本">
            <SettingsNote>{backendVersion ?? "—"}</SettingsNote>
          </SettingsRow>
          <SettingsRow
            label="鉴权"
            description={
              authRequired
                ? "控制台会先问一次令牌；输入后与聊天页共用同一个。"
                : "后端没配 API_TOKEN，控制台打开就能用。"
            }
          >
            <SettingsNote>{authRequired ? "需要令牌" : "未开启"}</SettingsNote>
          </SettingsRow>
        </SettingsGroup>
      </SettingsStack>
    </div>
  )
}
