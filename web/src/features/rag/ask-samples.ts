/** 问答页的三个一键示例：有引用作答 / 模型自陈无依据 / 低置信拒答。 */

export type AskSample = { label: string; question: string }

export const ASK_SAMPLES: AskSample[] = [
  { label: "有引用作答", question: "什么是稠密检索" },
  { label: "自陈无依据", question: "混合检索为什么用 RRF 而不是把两路分数加权相加？" },
  { label: "低置信拒答", question: "今天天气怎么样？" },
]

/** 默认问题：在现有语料上能真正命中引用。 */
export const DEFAULT_ASK_QUESTION = ASK_SAMPLES[0].question
