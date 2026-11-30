/** 表单里 `FieldLabel` 的统一字色。 */
export const formLabel = "text-foreground/80"

/** 协议的展示名：技术 id 仍写进请求，界面给人看的是这行字。 */
export const PROTOCOL_OPENAI_CHAT = "openai-chat"
export const PROTOCOL_ANTHROPIC = "anthropic-messages"

const PROTOCOL_LABELS: Record<string, string> = {
  [PROTOCOL_OPENAI_CHAT]: "OpenAI 兼容",
  [PROTOCOL_ANTHROPIC]: "Anthropic Messages",
}

export function protocolLabel(protocol: string): string {
  return PROTOCOL_LABELS[protocol] ?? protocol
}

const BALANCE_PRESET_LABELS: Record<string, string> = {
  "openai-billing": "one-api 类中转站",
  deepseek: "DeepSeek 官方",
  custom: "自定义接口",
}

export function balancePresetLabel(preset: string): string {
  return BALANCE_PRESET_LABELS[preset] ?? preset
}

/** `87.5` + `usd` → `$87.50`。不换算汇率，只标单位。 */
export function moneyText(amount: number, unit: string): string {
  return `${unit === "cny" ? "¥" : "$"}${amount.toFixed(2)}`
}
