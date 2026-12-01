/** 「更多」分区：通往网关管理台（`/console/`）的入口。 */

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

/** 控制台地址：生产是同源 `/console/`，开发期是 5174 端口的 `console.html`；用 `window.location.hostname` 而非写死 127.0.0.1，WSL / 局域网 / 端口转发下都成立。 */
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
        >
          <SettingsRow
            label="地址"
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
        >
          <SettingsRow label="版本">
            <SettingsNote>{backendVersion ?? "—"}</SettingsNote>
          </SettingsRow>
          <SettingsRow
            label="鉴权"
          >
            <SettingsNote>{authRequired ? "需要令牌" : "未开启"}</SettingsNote>
          </SettingsRow>
        </SettingsGroup>
      </SettingsStack>
    </div>
  )
}
