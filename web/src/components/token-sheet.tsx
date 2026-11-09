/**
 * Token 设置面板（Sheet）。
 *
 * 为什么是 Sheet 而不是 Dialog：仓库里没装 `dialog.tsx`（`sheet.tsx` 是基于
 * Radix Dialog 封装的），硬写一个 Dialog 会引入两套并存的无障碍实现。
 *
 * 安全边界（交接文档 §7.2）：token 只存 `localStorage`，不发往任何第三方，
 * 也不写进源码或 `.env`。所以这里必须把"存在浏览器本地"这件事明说，
 * 否则用户会以为它是服务端会话。
 */

import { useState } from "react"
import { EyeIcon, EyeOffIcon, KeyRoundIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { useAppState } from "@/lib/app-state"

export function TokenSheet() {
  const { tokenSheetOpen, setTokenSheetOpen } = useAppState()

  return (
    <Sheet open={tokenSheetOpen} onOpenChange={setTokenSheetOpen}>
      <SheetContent side="right" className="w-full sm:max-w-sm">
        {/* 表单是独立组件，Radix 在关闭时会卸载 Content，
            所以每次打开都是全新的 state —— 不需要用 effect 去"重置"表单，
            也就不会踩到 react/set-state-in-effect。 */}
        <TokenForm />
      </SheetContent>
    </Sheet>
  )
}

function TokenForm() {
  const { token, saveToken, setTokenSheetOpen } = useAppState()
  // 挂载时读一次已保存的值；卸载/再挂载就自然重置了。
  const [draft, setDraft] = useState(token)
  const [revealed, setRevealed] = useState(false)

  const trimmed = draft.trim()
  const dirty = trimmed !== token

  function handleSave() {
    saveToken(trimmed)
    setTokenSheetOpen(false)
    toast.success(trimmed ? "令牌已保存" : "令牌已清除")
  }

  function handleClear() {
    saveToken("")
    setDraft("")
    toast.success("令牌已清除")
  }

  return (
    <>
      <SheetHeader>
        <SheetTitle>访问令牌</SheetTitle>
        <SheetDescription>
          受保护的接口需要它，未配置时部分功能不可用。
        </SheetDescription>
      </SheetHeader>

      <div className="min-h-0 flex-1 overflow-y-auto px-4">
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor="api-token">令牌</FieldLabel>
            <div className="flex items-center gap-2">
              <Input
                id="api-token"
                // 用 text + CSS 遮蔽，而不是 type="password"：
                // password 会被浏览器密码管理器接管，在不该保存的场景弹提示。
                type="text"
                value={draft}
                onChange={(event) => {
                  setDraft(event.target.value)
                }}
                placeholder="粘贴访问令牌"
                autoComplete="off"
                spellCheck={false}
                className={
                  revealed
                    ? "font-mono"
                    : "font-mono [-webkit-text-security:disc]"
                }
              />
              <Button
                type="button"
                variant="outline"
                size="icon"
                onClick={() => {
                  setRevealed((current) => !current)
                }}
                aria-label={revealed ? "隐藏令牌" : "显示令牌"}
              >
                {revealed ? <EyeOffIcon /> : <EyeIcon />}
              </Button>
            </div>
            <FieldDescription>仅保存在当前浏览器。</FieldDescription>
          </Field>

          <Field orientation="horizontal">
            <Button
              variant="outline"
              size="sm"
              onClick={handleClear}
              disabled={token === "" && trimmed === ""}
            >
              <Trash2Icon />
              清除
            </Button>
            <FieldDescription>
              {token ? "已配置" : "未配置"}
            </FieldDescription>
          </Field>
        </FieldGroup>
      </div>

      <SheetFooter className="flex-row justify-end gap-2">
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setTokenSheetOpen(false)
          }}
        >
          取消
        </Button>
        <Button size="sm" onClick={handleSave} disabled={!dirty}>
          <KeyRoundIcon />
          保存
        </Button>
      </SheetFooter>
    </>
  )
}
