import { EyeIcon, EyeOffIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { cn } from "cn"

import { formLabel, PROTOCOL_ANTHROPIC, protocolLabel } from "./labels"
import type { ProviderFormApi } from "./use-provider-form"

/**
 * 身份字段：Provider ID / 显示名称 / API 地址 / API 协议 / API 密钥。
 *
 * 五条有信息量的规则都留在这里，控制台不要另写一份：
 * - ID 只在新增时可填（`disabled={!creating}`），创建后不能改；
 * - ID 的非法与重名分成两条提示，非法先报；
 * - 地址的 placeholder 与提示随协议变（Anthropic 填到 `/v1`，OpenAI 兼容填到 `/v1`）；
 * - 密钥框 `type="text"` + `-webkit-text-security`，不用 `type="password"`：
 *   密码框会招来浏览器密码管理器把 API 密钥当登录密码存；
 * - 编辑态密钥框初始为空，placeholder 说明「已保存 xxx，留空则不改」。
 */
export function ProviderIdentityFields({ form }: { form: ProviderFormApi }) {
  return (
    <>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field className="gap-1.5">
          <FieldLabel htmlFor="provider-id" className={formLabel}>
            Provider ID
          </FieldLabel>
          <Input
            id="provider-id"
            value={form.id}
            onChange={(event) => {
              form.setId(event.target.value)
            }}
            disabled={!form.creating}
            autoComplete="off"
            spellCheck={false}
            placeholder="acme"
            className="font-mono text-[13px]"
          />
          <FieldDescription>
            小写字母开头，最长 32 位，创建后不能改。
          </FieldDescription>
          {form.idMalformed ? (
            <FieldError>
              ID 只能用小写字母、数字和连字符，且必须以字母开头。
            </FieldError>
          ) : form.idTaken ? (
            <FieldError>
              {form.data.reserved_ids.includes(form.trimmedId)
                ? "这是内置 ID，不能复用。"
                : "已经有同名提供商了。"}
            </FieldError>
          ) : null}
        </Field>

        <Field className="gap-1.5">
          <FieldLabel htmlFor="provider-label" className={formLabel}>
            显示名称
          </FieldLabel>
          <Input
            id="provider-label"
            value={form.label}
            onChange={(event) => {
              form.setLabel(event.target.value)
            }}
            autoComplete="off"
            placeholder="Acme Claude"
          />
        </Field>
      </div>

      <Field className="gap-1.5">
        <FieldLabel htmlFor="provider-base-url" className={formLabel}>
          API 地址
        </FieldLabel>
        <Input
          id="provider-base-url"
          value={form.baseUrl}
          onChange={(event) => {
            form.setBaseUrl(event.target.value)
          }}
          autoComplete="off"
          spellCheck={false}
          placeholder={
            form.protocol === PROTOCOL_ANTHROPIC
              ? "https://api.anthropic.com"
              : "https://api.deepseek.com/v1"
          }
          className="font-mono text-[13px]"
        />
        <FieldDescription>
          {form.protocol === PROTOCOL_ANTHROPIC ? (
            <>
              填到域名或 <code className="font-mono">/v1</code> 为止，不要带
              <code className="font-mono">/v1/messages</code>。
            </>
          ) : (
            <>
              到 <code className="font-mono">/v1</code> 为止，不要带
              <code className="font-mono">/chat/completions</code>。
            </>
          )}
        </FieldDescription>
      </Field>

      <Field className="gap-1.5">
        <FieldLabel htmlFor="provider-protocol" className={formLabel}>
          API 协议
        </FieldLabel>
        <Select
          value={form.protocol}
          onValueChange={(next) => {
            form.setProtocol(next)
          }}
        >
          <SelectTrigger id="provider-protocol" className="w-full text-[13px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {form.data.protocols.map((item) => (
              <SelectItem key={item} value={item}>
                {protocolLabel(item)}（{item}）
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Field>

      <Field className="gap-1.5">
        <FieldLabel htmlFor="provider-api-key" className={formLabel}>
          API 密钥
        </FieldLabel>
        <div className="relative">
          <Input
            id="provider-api-key"
            value={form.apiKey}
            onChange={(event) => {
              form.setApiKey(event.target.value)
            }}
            // type 保持 text，用 -webkit-text-security 遮住：
            // 密码框会招来浏览器密码管理器的自动填充，把 API 密钥当登录密码存。
            type="text"
            autoComplete="off"
            spellCheck={false}
            placeholder={
              form.editing?.has_key
                ? `已保存 ${form.editing.key_hint}，留空则不改`
                : "粘贴该服务的 API 密钥"
            }
            className={cn(
              "pr-9 font-mono text-[13px]",
              !form.revealKey && "[-webkit-text-security:disc]"
            )}
          />
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={form.revealKey ? "隐藏密钥" : "显示密钥"}
            className="absolute top-1/2 right-1 -translate-y-1/2 text-muted-foreground"
            onClick={() => {
              form.setRevealKey((current) => !current)
            }}
          >
            {form.revealKey ? <EyeOffIcon /> : <EyeIcon />}
          </Button>
        </div>
        <FieldDescription>只写不读，保存后只回显掩码。</FieldDescription>
      </Field>
    </>
  )
}
