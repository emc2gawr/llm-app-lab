/**
 * 问答页的三个一键示例 + 默认问题。
 *
 * 单独一个 .ts 文件的两个原因：
 * 1. 示例是数据不是组件，放在页面文件里会让「组件文件」变胖；
 * 2. `rag-workspace-provider.tsx` 要用默认问题当输入框初值，而它不能
 *    反过来 import 一个 .tsx（会和 ask-page 形成循环）。
 *
 * 为什么给三个示例：这三种行为是问答最该被看到的东西（有引用作答 /
 * 模型自陈无依据 / 低置信拒答），但它们在同一个问题里不可能同时出现。
 * 点一下就能对照，不用自己想问题。三条都是在真实语料上验证过的。
 */

export type AskSample = { label: string; question: string }

export const ASK_SAMPLES: AskSample[] = [
  { label: "有引用作答", question: "什么是稠密检索" },
  { label: "自陈无依据", question: "混合检索为什么用 RRF 而不是把两路分数加权相加？" },
  { label: "低置信拒答", question: "今天天气怎么样？" },
]

/** 默认问题取第一条：它能在现有语料上真正命中引用，不是空转。 */
export const DEFAULT_ASK_QUESTION = ASK_SAMPLES[0].question
