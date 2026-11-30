/**
 * 渠道写表单（P2 · T4）。
 *
 * 字段、派生量与提交规则全在共享层 `features/provider-form/` —— 和设置里
 * 「模型提供商」用的是同一套 hook 与同一批字段组件（F1 抽出来的那份）。
 * 这个文件只决定三件事：
 *
 * 1. **容器是右侧抽屉**（`ui/sheet.tsx`）。借自 new-api 的渠道抽屉：
 *    `features/channels/components/drawers/channel-mutate-drawer.tsx`。
 *    渠道表单字段多（ID / 名称 / 地址 / 协议 / 密钥 / 模型目录 / 余额），
 *    居中弹窗会把背后的清单整个盖掉，抽屉还能看见"我正在改哪一家"。
 *
 * 2. **覆盖类操作要二次确认**（J1）。编辑态填了新密钥时，「保存」先变成
 *    「确认替换并保存」—— 密钥只写不读，填错就再也拿不回来，这一步值得多
 *    问一句。删除的二次确认在列表那一侧（`providers-page.tsx`）。
 *
 * 3. **整个文件是懒加载的独立 chunk**。它把 Select / Checkbox /
 *    Collapsible / 字段组件一起带走，控制台入口 bundle 不因此变大
 *    （R2 口径：入口 gzip 增量 < 1 kB）。
 *
 * 抽屉每次打开都由调用方用 `key` 重新挂载，所以 hook 里的草稿不会串到下一家。
 */

import { useState } from "react"
import { LoaderCircleIcon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { FieldGroup } from "@/components/ui/field"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { BalanceFields } from "@/features/provider-form/balance-fields"
import { ProviderIdentityFields } from "@/features/provider-form/fields"
import { ModelsField } from "@/features/provider-form/models-field"
import {
  useProviderForm,
  type DiscoverDraft,
  type DiscoverSaved,
} from "@/features/provider-form/use-provider-form"
import { SettingsNote } from "@/features/settings/settings-chrome"
import { ApiError, type ProviderListResponse, type ProviderPublic } from "@/lib/api"

export function ProviderWriteSheet({
  mode,
  editing,
  data,
  discoverSaved,
  discoverDraft,
  onOpenChange,
  onSaved,
}: {
  mode: "create" | "edit"
  editing?: ProviderPublic
  data: ProviderListResponse
  discoverSaved: DiscoverSaved
  discoverDraft: DiscoverDraft
  onOpenChange: (open: boolean) => void
  onSaved: () => void
}) {
  const form = useProviderForm({
    mode,
    editing,
    data,
    discoverSaved,
    discoverDraft,
    onSaved,
    // 404 = 这家渠道在别处被删了：抽屉里的修改已经没有落点，关掉并刷新，
    // 不要把用户留在「改一个不存在的东西」的状态里。
    onSaveError: (error) => {
      if (error instanceof ApiError && error.status === 404) {
        toast.error("这家渠道已经不在了，列表已刷新")
        onOpenChange(false)
        onSaved()
      }
    },
  })

  // 只有「编辑态 + 填了新密钥」才需要这一步：新增态没有旧密钥可覆盖。
  const [confirmingKey, setConfirmingKey] = useState(false)

  function handlePrimary() {
    if (!form.creating && form.apiKey.trim() !== "") {
      setConfirmingKey(true)
      return
    }
    void form.handleSave()
  }

  return (
    <Sheet open onOpenChange={onOpenChange}>
      <SheetContent side="right" className="gap-0 p-0 sm:max-w-lg">
        <SheetHeader className="border-b border-border/60">
          <SheetTitle className="text-[15px] font-medium tracking-tight">
            {form.creating ? "新建渠道" : `编辑渠道 ${editing?.id ?? ""}`}
          </SheetTitle>
          <SheetDescription className="text-xs leading-relaxed text-muted-foreground">
            密钥只写不读：服务端只回传末四位。留空表示不改动已保存的密钥。
          </SheetDescription>
        </SheetHeader>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          <FieldGroup className="gap-4">
            <ProviderIdentityFields form={form} />
            <ModelsField form={form}>
              {/* 余额折叠块在设置页里也长在「模型目录」块内部，位置一致。 */}
              <BalanceFields form={form} />
            </ModelsField>
          </FieldGroup>

          {form.saveError ? (
            <div className="mt-3">
              <SettingsNote tone="warning">{form.saveError}</SettingsNote>
            </div>
          ) : null}
        </div>

        <SheetFooter className="flex-row items-center justify-end gap-2 border-t border-border/60 px-5 py-3">
          {confirmingKey ? (
            <>
              <p className="mr-auto text-xs text-red-600 dark:text-red-400">
                这会替换已保存的密钥。
              </p>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                disabled={form.saving}
                onClick={() => {
                  setConfirmingKey(false)
                }}
              >
                取消
              </Button>
              <Button
                type="button"
                size="sm"
                className="bg-foreground text-background hover:bg-foreground/90"
                disabled={form.saving}
                onClick={() => {
                  setConfirmingKey(false)
                  void form.handleSave()
                }}
              >
                {form.saving ? <LoaderCircleIcon className="animate-spin" /> : null}
                确认替换并保存
              </Button>
            </>
          ) : (
            <>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                disabled={form.saving}
                onClick={() => {
                  onOpenChange(false)
                }}
              >
                取消
              </Button>
              <Button
                type="button"
                size="sm"
                className="bg-foreground text-background hover:bg-foreground/90"
                disabled={!form.canSave}
                onClick={handlePrimary}
              >
                {form.saving ? <LoaderCircleIcon className="animate-spin" /> : null}
                {form.creating ? "创建渠道" : "保存"}
              </Button>
            </>
          )}
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
