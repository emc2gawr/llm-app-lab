/** 访问令牌分区：令牌只存 `localStorage`（`lib/api.ts` 的 `TOKEN_STORAGE_KEY`），与提供商密钥分开；输入用 `type="text"` + `[-webkit-text-security:disc]`，避免被密码管理器接管。 */

import { EyeIcon, EyeOffIcon, KeyRoundIcon, Trash2Icon } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Field,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { SettingsNote, SettingsPageHeader, SettingsStack } from "@/features/settings/settings-chrome"
import { useAppState } from "@/lib/app-state"

export function TokenSection() {
  const { token, saveToken, setSettingsOpen } = useAppState()
  // 挂载时读一次已保存的值；切分区会卸载重挂，自然就是最新值。
  const [draft, setDraft] = useState(token)
  const [revealed, setRevealed] = useState(false)

  const trimmed = draft.trim()
  const dirty = trimmed !== token

  function handleSave() {
    saveToken(trimmed)
    setSettingsOpen(false)
    toast.success(trimmed ? "令牌已保存" : "令牌已清除")
  }

  function handleClear() {
    saveToken("")
    setDraft("")
    toast.success("令牌已清除")
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <SettingsStack>
        <SettingsPageHeader title="访问令牌" />

        <FieldGroup className="gap-4">
          <Field className="gap-1.5">
            <FieldLabel htmlFor="api-token" className="text-foreground/80">
              令牌
            </FieldLabel>
            <div className="flex items-center gap-2">
              <Input
                id="api-token"
                // 不用 type="password"：会被浏览器密码管理器接管。
                type="text"
                value={draft}
                onChange={(event) => {
                  setDraft(event.target.value)
                }}
                placeholder="粘贴访问令牌"
                autoComplete="off"
                spellCheck={false}
                className={
                  revealed ? "font-mono" : "font-mono [-webkit-text-security:disc]"
                }
              />
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="text-muted-foreground"
                onClick={() => {
                  setRevealed((current) => !current)
                }}
                aria-label={revealed ? "隐藏令牌" : "显示令牌"}
              >
                {revealed ? <EyeOffIcon /> : <EyeIcon />}
              </Button>
            </div>
          </Field>

          <Field orientation="horizontal" className="gap-2">
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              onClick={handleClear}
              disabled={token === "" && trimmed === ""}
            >
              <Trash2Icon />
              清除
            </Button>
            <SettingsNote>{token ? "已配置" : "未配置"}</SettingsNote>
          </Field>
        </FieldGroup>
      </SettingsStack>

      <div className="mt-6 flex items-center justify-end gap-2 border-t border-border/60 pt-3">
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          onClick={() => {
            setSettingsOpen(false)
          }}
        >
          取消
        </Button>
        {/* 主动作走 ink 观感：前景色底 + 背景色字。全站唯一一档"实心"按钮
            留给一次性确认动作，保存属于这一类。 */}
        <Button
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          onClick={handleSave}
          disabled={!dirty}
        >
          <KeyRoundIcon />
          保存
        </Button>
      </div>
    </div>
  )
}
