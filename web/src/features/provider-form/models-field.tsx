import type { ReactNode } from "react"
import {
  ChevronRightIcon,
  DownloadIcon,
  LoaderCircleIcon,
} from "lucide-react"

import { collapsePanel } from "@/components/assistant-ui/elements/surfaces"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { FieldError } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { SettingsNote } from "@/features/settings/settings-chrome"
import { cn } from "cn"

import { Chip } from "./chip"
import type { ProviderFormApi } from "./use-provider-form"

/**
 * 「模型目录」块：发现候选 → 勾选 → 合并 → 手填兜底。
 *
 * 两段式是刻意的：点「获取可用模型」只把候选放进草稿，点「更新列表」才写进
 * 要提交的 `models`。上游一次返回几十个模型时，误点一下就把列表覆盖掉是不
 * 可接受的。
 *
 * `children` 会插在「手填」之后、「超出上限」提示之前 —— 设置页把余额查询折
 * 叠块放在这里（DOM 与重构前逐字一致）；控制台把 `<BalanceFields>` 当独立块
 * 用，不传 children。
 */
export function ModelsField({
  form,
  children,
}: {
  form: ProviderFormApi
  children?: ReactNode
}) {
  const { discovery } = form
  return (
    <div className="flex min-w-0 flex-col gap-2 border-t border-border/60 pt-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-[13px] leading-snug">模型目录</p>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="shrink-0 px-2 text-[11px] text-muted-foreground"
          disabled={
            form.trimmedBaseUrl === "" || discovery.phase === "loading"
          }
          onClick={() => void form.handleDiscover()}
        >
          {discovery.phase === "loading" ? (
            <LoaderCircleIcon className="animate-spin" />
          ) : (
            <DownloadIcon />
          )}
          获取可用模型
        </Button>
      </div>

      {discovery.phase === "loading" ? (
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          正在向上游询问模型…
        </p>
      ) : null}

      {discovery.phase === "failed" ? (
        <SettingsNote tone="warning">{discovery.message}</SettingsNote>
      ) : null}

      {discovery.phase === "ready" ? (
        <div className="flex min-w-0 flex-col gap-2 rounded-xl bg-background/60 p-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={form.filter}
              onChange={(event) => {
                form.setFilter(event.target.value)
              }}
              placeholder="筛选模型 ID"
              autoComplete="off"
              spellCheck={false}
              className="h-7 min-w-40 flex-1 font-mono text-[11px]"
            />
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="text-muted-foreground"
              onClick={() => {
                form.setPicked(form.filtered)
              }}
            >
              全选
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="text-muted-foreground"
              onClick={() => {
                form.setPicked([])
              }}
            >
              清空
            </Button>
          </div>

          <div className="flex max-h-48 flex-col gap-0.5 overflow-y-auto">
            {form.filtered.length === 0 ? (
              <p className="px-1 py-2 text-[11px] text-muted-foreground">
                没有匹配「{form.filter}」的模型。
              </p>
            ) : (
              form.filtered.map((model) => (
                <label
                  key={model}
                  className="flex cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 transition-colors duration-200 hover:bg-foreground/[0.04] motion-reduce:transition-none"
                >
                  <Checkbox
                    checked={form.picked.includes(model)}
                    onCheckedChange={() => {
                      form.togglePicked(model)
                    }}
                  />
                  <span className="truncate font-mono text-[11px] text-muted-foreground">
                    {model}
                  </span>
                </label>
              ))
            )}
          </div>

          {form.discovered.length >= form.data.max_models ? (
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              {`上游返回的模型达到上限 ${form.data.max_models} 个，这里只列出前 ${form.data.max_models} 个；其余的请用下方「手填模型 ID」补上。`}
            </p>
          ) : null}

          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] text-muted-foreground">
              已选 {form.picked.length} / {form.discovered.length} 个
            </span>
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="xs"
                className="text-muted-foreground"
                onClick={() => {
                  form.setDiscovery({ phase: "idle" })
                  form.setPicked([])
                }}
              >
                取消
              </Button>
              <Button
                type="button"
                size="xs"
                disabled={form.picked.length === 0}
                className="bg-foreground text-background hover:bg-foreground/90"
                onClick={form.handleApplyDiscovery}
              >
                更新列表
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      {form.mergedModels.length === 0 ? (
        <div className="flex flex-col gap-1 rounded-xl border border-dashed border-border/60 px-3 py-3">
          <p className="text-[13px] leading-snug">还没有任何模型</p>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-1">
          {form.mergedModels.map((model) => {
            const fromManual = form.manualIds.includes(model)
            const removable = form.models.includes(model)
            return (
              <Chip
                key={model}
                tone="neutral"
                title={
                  removable
                    ? "点击移除"
                    : "来自手填清单，清掉下面文本框里的那一行即可"
                }
                className={cn(
                  "font-mono",
                  removable && "cursor-pointer hover:bg-foreground/[0.10]"
                )}
              >
                {removable ? (
                  <button
                    type="button"
                    className="cursor-pointer"
                    onClick={() => {
                      form.setModels((current) =>
                        current.filter((item) => item !== model)
                      )
                    }}
                  >
                    {model}
                  </button>
                ) : (
                  <span>{model}</span>
                )}
                {fromManual && !removable ? (
                  <span className="text-[11px] opacity-60">手填</span>
                ) : null}
              </Chip>
            )
          })}
          <span className="font-mono text-[11px] text-muted-foreground">
            共 {form.mergedModels.length} / {form.data.max_models}
          </span>
        </div>
      )}

      <Collapsible open={form.manualOpen} onOpenChange={form.setManualOpen}>
        <CollapsibleTrigger
          type="button"
          className="inline-flex w-fit items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
        >
          <ChevronRightIcon
            className={cn(
              "size-3 transition-transform duration-200 motion-reduce:transition-none",
              form.manualOpen && "rotate-90"
            )}
          />
          手填模型 ID（每行一个）
        </CollapsibleTrigger>
        <CollapsibleContent className={collapsePanel}>
          <div className="flex flex-col gap-1.5 pt-2">
            <Textarea
              value={form.manualText}
              onChange={(event) => {
                form.setManualText(event.target.value)
              }}
              spellCheck={false}
              placeholder={"qwen2.5-7b-instruct\nbge-m3"}
              className="min-h-20 font-mono text-[11px]"
            />
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              目录外的 ID 也能用（已解析 {form.manualIds.length} 个）。
            </p>
          </div>
        </CollapsibleContent>
      </Collapsible>

      {children}

      {form.tooManyModels ? (
        <FieldError>
          模型数超过上限 {form.data.max_models} 个，请先删掉一些。
        </FieldError>
      ) : null}
    </div>
  )
}
