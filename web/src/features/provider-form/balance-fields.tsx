import { ChevronRightIcon } from "lucide-react"

import { collapsePanel } from "@/components/assistant-ui/elements/surfaces"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { cn } from "cn"

import { formLabel } from "./labels"
import type { ProviderFormApi } from "./use-provider-form"

/**
 * 余额查询（可选）折叠块。
 *
 * 三种状态对应用户心智，也正好对应后端 `BalanceIn` 与 PATCH 语义：
 * - 开关关着 → 提交 `null`（对后端就是「关掉」这个能力）；
 * - 开关打开 + preset/unit（+ custom 的 url/path/per_unit）→ 提交对象；
 * - 编辑时压根没碰这组字段 → 请求体里不带 `balance`，后端保持原配置。
 *
 * `per_unit` 是「返回值 ÷ 这个数 = 金额」（分 → 美元填 100）。非正数或空值一律
 * 退回 1，避免把 0 发出去让后端 422。
 */
export function BalanceFields({ form }: { form: ProviderFormApi }) {
  return (
    <Collapsible open={form.balanceOpen} onOpenChange={form.setBalanceOpen}>
      <CollapsibleTrigger
        type="button"
        className="inline-flex w-fit items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
      >
        <ChevronRightIcon
          className={cn(
            "size-3 transition-transform duration-200 motion-reduce:transition-none",
            form.balanceOpen && "rotate-90"
          )}
        />
        余额查询（可选）{form.balanceOn ? "· 已开启" : ""}
      </CollapsibleTrigger>
      <CollapsibleContent className={collapsePanel}>
        <div className="flex flex-col gap-3 pt-2">
          <label className="flex items-start gap-2 text-[11px] leading-relaxed text-muted-foreground">
            <Checkbox
              checked={form.balanceOn}
              onCheckedChange={() => {
                form.setBalanceOn((current) => !current)
              }}
            />
            每次模型调用前后各读一次余额，用差值估算这次花了多少
          </label>

          {form.balanceOn ? (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field className="gap-1.5">
                  <FieldLabel className={formLabel} htmlFor="balance-preset">
                    查询方式
                  </FieldLabel>
                  <Select
                    value={form.balancePreset}
                    onValueChange={form.setBalancePreset}
                  >
                    <SelectTrigger id="balance-preset">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="openai-billing">
                        one-api 类中转站
                      </SelectItem>
                      <SelectItem value="deepseek">DeepSeek 官方</SelectItem>
                      <SelectItem value="custom">自定义接口</SelectItem>
                    </SelectContent>
                  </Select>
                  <FieldDescription>
                    {form.balancePreset === "openai-billing"
                      ? "走 /dashboard/billing/subscription 与 usage，额度减已用"
                      : form.balancePreset === "deepseek"
                        ? "走 /user/balance，取 total_balance"
                        : "自己填地址与 JSON 路径，按 per_unit 换算"}
                  </FieldDescription>
                </Field>

                <Field className="gap-1.5">
                  <FieldLabel className={formLabel} htmlFor="balance-unit">
                    余额单位
                  </FieldLabel>
                  <Select value={form.balanceUnit} onValueChange={form.setBalanceUnit}>
                    <SelectTrigger id="balance-unit">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="usd">美元（USD）</SelectItem>
                      <SelectItem value="cny">人民币（CNY）</SelectItem>
                    </SelectContent>
                  </Select>
                  <FieldDescription>
                    不换算汇率：人民币与美元分开显示
                  </FieldDescription>
                </Field>
              </div>

              {form.balancePreset === "custom" ? (
                <>
                  <Field className="gap-1.5">
                    <FieldLabel className={formLabel} htmlFor="balance-url">
                      余额接口地址
                    </FieldLabel>
                    <Input
                      id="balance-url"
                      value={form.balanceUrl}
                      onChange={(event) => {
                        form.setBalanceUrl(event.target.value)
                      }}
                      spellCheck={false}
                      placeholder="/api/credits 或 https://gw.example/credits"
                      className="font-mono text-[12px]"
                    />
                    <FieldDescription>
                      以 / 开头则拼在 API 地址后面
                    </FieldDescription>
                  </Field>

                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field className="gap-1.5">
                      <FieldLabel className={formLabel} htmlFor="balance-path">
                        JSON 路径
                      </FieldLabel>
                      <Input
                        id="balance-path"
                        value={form.balancePath}
                        onChange={(event) => {
                          form.setBalancePath(event.target.value)
                        }}
                        spellCheck={false}
                        placeholder="data.balance"
                        className="font-mono text-[12px]"
                      />
                      <FieldDescription>
                        留空表示响应本身就是数字
                      </FieldDescription>
                    </Field>

                    <Field className="gap-1.5">
                      <FieldLabel
                        className={formLabel}
                        htmlFor="balance-per-unit"
                      >
                        换算比例
                      </FieldLabel>
                      <Input
                        id="balance-per-unit"
                        value={form.balancePerUnit}
                        onChange={(event) => {
                          form.setBalancePerUnit(event.target.value)
                        }}
                        inputMode="decimal"
                        placeholder="100"
                        className="font-mono text-[12px]"
                      />
                      <FieldDescription>
                        返回值 ÷ 这个数 = 金额（分 → 美元填 100）
                      </FieldDescription>
                    </Field>
                  </div>
                </>
              ) : null}

              <p className="text-[11px] leading-relaxed text-muted-foreground">
                采集在后台线程里做，查询失败不影响聊天；余额快照存
                data/balance.sqlite3。
              </p>
            </>
          ) : null}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}
