/**
 * 设置抽屉 —— 两页：访问令牌 / 模型提供商。
 *
 * 为什么把原来的「令牌」面板扩成两页 tabs，而不是新加一个 tab 到左侧导航：
 * 交接文档 §0.3 记过「5 tab 被推翻两次最终 4 页」——左侧那四个是**工作区**
 * （对话 / 检索 / 问答 / 运行），而令牌和提供商都是**配置**，用完就关。
 * 把配置塞进工作区导航会让「我在哪一页」这件事变模糊。
 *
 * 为什么用 Sheet 而不是 Dialog：仓库里没装 `dialog.tsx`（`sheet.tsx` 是基于
 * Radix Dialog 封装的），硬写一个 Dialog 会引入两套并存的无障碍实现。
 *
 * 安全边界（交接文档 §7.2）：**访问令牌**只存 `localStorage`，不发往任何第三方；
 * **提供商密钥**只存服务端 `data/providers.json`，永远不回传浏览器（见
 * `features/settings/providers-section.tsx` 的头注释）。两者刻意分开：
 * 前者是「这台浏览器凭什么访问后端」，后者是「后端凭什么访问上游」。
 */

import { useState } from "react"
import { EyeIcon, EyeOffIcon, KeyRoundIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"

import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ProvidersSection } from "@/features/settings/providers-section"
import { useAppState } from "@/lib/app-state"

export function SettingsSheet() {
  const { settingsOpen, setSettingsOpen } = useAppState()

  return (
    <Sheet open={settingsOpen} onOpenChange={setSettingsOpen}>
      <SheetContent
        side="right"
        // `data-[side=right]:w-full!` 的 `!` 是必须的：sheet.tsx 内建了
        // `data-[side=right]:w-3/4`，属性选择器优先级高于普通类，
        // 不加 `!` 时窄屏（如 390px）抽屉只有 3/4 宽、右边露出背景。
        className="data-[side=right]:w-full! sm:max-w-lg"
      >
        <SheetHeader>
          <SheetTitle>设置</SheetTitle>
          <SheetDescription>
            访问令牌存在这台浏览器；提供商的密钥只存在服务端。
          </SheetDescription>
        </SheetHeader>

        {/* min-h-0 flex-1：让 Tabs 填满 Content 的剩余高度，
            再由每个面板自己滚 —— 否则内容一长整块抽屉会溢出到屏幕外。 */}
        <Tabs defaultValue="token" className="min-h-0 flex-1 gap-3 px-4">
          <TabsList className="w-full">
            <TabsTrigger value="token">访问令牌</TabsTrigger>
            <TabsTrigger value="providers">模型提供商</TabsTrigger>
          </TabsList>

          <TabsContent
            value="token"
            className="flex min-h-0 flex-1 flex-col overflow-y-auto"
          >
            <TokenPanel />
          </TabsContent>

          <TabsContent
            value="providers"
            className="min-h-0 flex-1 overflow-y-auto"
          >
            <ProvidersSection />
          </TabsContent>
        </Tabs>
      </SheetContent>
    </Sheet>
  )
}

/** 原「令牌」面板原样迁进来，只把底部动作行从 SheetFooter 改成普通一行。 */
function TokenPanel() {
  const { token, saveToken, setSettingsOpen } = useAppState()
  // 挂载时读一次已保存的值；切 tab / 关抽屉都会卸载重挂，自然就是最新值。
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
    <div className="flex min-h-0 flex-1 flex-col gap-4">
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
                revealed ? "font-mono" : "font-mono [-webkit-text-security:disc]"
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
          <FieldDescription>
            仅保存在当前浏览器，用于访问受保护接口。
          </FieldDescription>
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
          <FieldDescription>{token ? "已配置" : "未配置"}</FieldDescription>
        </Field>
      </FieldGroup>

      <div className="mt-auto flex items-center justify-end gap-2 pt-2">
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setSettingsOpen(false)
          }}
        >
          取消
        </Button>
        <Button size="sm" onClick={handleSave} disabled={!dirty}>
          <KeyRoundIcon />
          保存
        </Button>
      </div>
    </div>
  )
}
