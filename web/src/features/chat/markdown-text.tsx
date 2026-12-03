"use client"

/**
 * 对话正文的 Markdown 渲染（对话档、任务档与问答共用）；公式支持 `$…$` / `$$…$$` 与 `\(…\)` / `\[…\]` 两种定界符，`\ce{…}` 化学式由 mhchem 扩展渲染；全程无 `dangerouslySetInnerHTML`。
 */

import "katex/dist/katex.min.css"
import "katex/contrib/mhchem"

import { isValidElement, type ReactNode } from "react"
import Markdown, { type Components } from "react-markdown"
import rehypeKatex from "rehype-katex"
import remarkBreaks from "remark-breaks"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"
import { CheckIcon, CopyIcon } from "lucide-react"

import {
  codeScroll,
  codeSurface,
  field,
  ghostButton,
  mono,
} from "@/components/assistant-ui/elements/surfaces"
import { useCopyToClipboard } from "@/components/assistant-ui/utils/use-copy-to-clipboard"
import { cn } from "cn"

/**
 * `remark-gfm`：表格、删除线、任务列表；`remark-breaks`：段内换行渲染成 `<br>`（原本是 pre-wrap，不补会退步）；
 * `remark-math` + `rehype-katex`：行内与块级公式。
 * 放模块级常量：`react-markdown` 把数组身份当配置变化，每帧新建会重跑插件初始化。
 */
const REMARK_PLUGINS = [remarkGfm, remarkBreaks, remarkMath]
const REHYPE_PLUGINS = [rehypeKatex]

const LANGUAGE_PATTERN = /language-([\w+#.-]+)/

/** React 子节点里的纯文本（代码块内容走这条路，不依赖 hast 类型）。 */
function nodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") {
    return String(node)
  }
  if (Array.isArray(node)) {
    return node.map(nodeText).join("")
  }
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return nodeText(node.props.children)
  }
  return ""
}

/** 围栏代码的语言：`pre` 的子节点是 `<code className="language-python">`。 */
function languageOf(node: ReactNode): string {
  const child = Array.isArray(node) ? node[0] : node
  if (!isValidElement<{ className?: string }>(child)) {
    return ""
  }
  const className = child.props.className
  if (typeof className !== "string") {
    return ""
  }
  return LANGUAGE_PATTERN.exec(className)?.[1] ?? ""
}

/**
 * 围栏代码块：头部一条（语言 + 复制），正文横向滚动；底色用 `field` 档（规则 2）。
 */
function CodeBlock({ children }: { children?: ReactNode }) {
  const { isCopied, copyToClipboard } = useCopyToClipboard()
  const language = languageOf(children)
  // 末尾那个换行是围栏自身的，`whitespace-pre` 下会多出一行空白。
  const code = nodeText(children).replace(/\n$/, "")

  return (
    <div className={cn("my-3 overflow-hidden rounded-xl", field)}>
      <div className="flex items-center justify-between gap-3 px-3 pt-2 pb-1.5">
        <span className={cn(mono, "text-muted-foreground lowercase")}>
          {language || "text"}
        </span>
        <button
          type="button"
          aria-label="复制代码"
          title="复制代码"
          onClick={() => copyToClipboard(code)}
          className={cn(ghostButton, "size-6 shrink-0")}
        >
          {isCopied ? (
            <CheckIcon className="size-3.5" />
          ) : (
            <CopyIcon className="size-3.5" />
          )}
        </button>
      </div>
      <div className={cn(codeScroll, "px-3 pb-3")}>
        <div className={codeSurface}>
          <code className="font-mono text-xs leading-relaxed whitespace-pre">
            {code}
          </code>
        </div>
      </div>
    </div>
  )
}

/**
 * 一套组件映射；`compact` 是用户气泡里那份（段落与大标题外间距更小）。
 */
function buildComponents(compact: boolean): Components {
  const blockGap = compact ? "my-2" : "my-3"
  // 列表项里的 `<p>`（loose list）会额外撑高，收掉首尾。
  const inBlock = "[&>p:first-child]:mt-0 [&>p:last-child]:mb-0"

  return {
    // 段落间距交给 blockGap；首尾归容器（`flex gap-2` 那层）管，否则顶部多一段空白。
    p: ({ children }) => (
      <p className={cn(blockGap, "first:mt-0 last:mb-0")}>{children}</p>
    ),

    // 标题只调字号不调字重（规则 3）；窄列里 `text-2xl` 会把版面撕开。
    h1: ({ children }) => (
      <h1 className="mt-5 mb-2 text-[17px] font-medium tracking-tight first:mt-0">
        {children}
      </h1>
    ),
    h2: ({ children }) => (
      <h2 className="mt-5 mb-2 text-[15px] font-medium tracking-tight first:mt-0">
        {children}
      </h2>
    ),
    h3: ({ children }) => (
      <h3 className="mt-4 mb-1.5 text-[14px] font-medium tracking-tight first:mt-0">
        {children}
      </h3>
    ),
    h4: ({ children }) => (
      <h4 className="mt-4 mb-1.5 text-[13.5px] font-medium first:mt-0">
        {children}
      </h4>
    ),
    h5: ({ children }) => (
      <h5 className="mt-3 mb-1 text-[13.5px] font-medium first:mt-0">
        {children}
      </h5>
    ),
    h6: ({ children }) => (
      <h6 className="mt-3 mb-1 text-[13px] font-medium text-foreground/80 first:mt-0">
        {children}
      </h6>
    ),

    // 模型用 `**粗**` 标关键结论，浏览器 700 在这里等于第三档字重，压到 `font-medium` + 提亮。
    strong: ({ children }) => (
      <strong className="font-medium text-foreground">{children}</strong>
    ),
    em: ({ children }) => <em className="italic">{children}</em>,
    del: ({ children }) => (
      <del className="text-muted-foreground line-through">{children}</del>
    ),

    // 链接不加装饰色（规则 5）；外链一律新窗口，`noopener` 必须，否则新页面能反向导航。
    a: ({ children, href }) => (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        className="break-words text-foreground underline decoration-foreground/30 underline-offset-2 transition-colors hover:decoration-foreground/60"
      >
        {children}
      </a>
    ),

    // 列表：`pl-5` 给 marker 留位。
    // `list-none` 不能加在 `<ul>`：GFM 给整个列表加 `contains-task-list`，混排列表会把普通项圆点一起吃没；
    // 判据必须下沉到 `<li>` 的 `task-list-item`。
    ul: ({ children }) => (
      <ul className={cn(blockGap, "list-disc pl-5")}>{children}</ul>
    ),
    ol: ({ children }) => (
      <ol className={cn(blockGap, "list-decimal pl-5")}>{children}</ol>
    ),
    li: ({ children, className }) => (
      <li
        className={cn(
          "my-1 first:mt-0 last:mb-0",
          inBlock,
          // 带勾选框的条目不要圆点。
          className?.includes("task-list-item") ? "list-none" : undefined,
          className,
        )}
      >
        {children}
      </li>
    ),
    // 勾选框自己画：原生 `<input disabled checked>` 观感突兀，且 `checked` 不带 `onChange` 会触发 React 只读警告；
    // 纯展示件，故 `aria-hidden`，状态由条目文字传达。
    input: ({ checked }) => (
      <span
        aria-hidden="true"
        className={cn(
          "mr-1.5 inline-flex size-3 translate-y-[1px] items-center justify-center rounded-lg border align-baseline",
          checked
            ? "border-foreground/40 bg-foreground/40 text-background"
            : "border-border bg-transparent",
        )}
      >
        {checked ? <CheckIcon className="size-2" strokeWidth={3} /> : null}
      </span>
    ),

    // 引用：一条左侧竖线，不换底色（规则 2 只有两档表面，这里不算新一档）。
    blockquote: ({ children }) => (
      <blockquote
        className={cn(
          blockGap,
          "border-l-2 border-border pl-3 text-foreground/70",
          inBlock,
        )}
      >
        {children}
      </blockquote>
    ),

    hr: () => <hr className={cn(compact ? "my-4" : "my-6", "border-border/60")} />,

    // 行内码：`rounded-lg` 是小徽标档；`0.88em` 防止等宽字体破坏行距。
    code: ({ children, className }) =>
      className?.includes("language-") ? (
        <code className="font-mono text-[0.9em]">{children}</code>
      ) : (
        <code className="rounded-lg bg-foreground/[0.06] px-[0.35em] py-[0.15em] font-mono text-[0.88em] break-words dark:bg-foreground/[0.1]">
          {children}
        </code>
      ),
    // 围栏代码整体接管，不复用它的 `<pre>`（否则代码块里再套一层滚动容器）。
    pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,

    // 表格窄列里横向滚动：`w-max min-w-full` 让短表铺满、长表按内容溢出。
    table: ({ children }) => (
      <div className={cn(blockGap, codeScroll)}>
        <table className="w-max min-w-full border-collapse text-left text-[13px]">
          {children}
        </table>
      </div>
    ),
    thead: ({ children }) => (
      <thead className="text-foreground/80">{children}</thead>
    ),
    th: ({ children, align }) => (
      <th
        className={cn(
          "border-b border-border/60 px-3 py-1.5 font-medium whitespace-nowrap",
          align === "center"
            ? "text-center"
            : align === "right"
              ? "text-right"
              : "text-left",
        )}
      >
        {children}
      </th>
    ),
    td: ({ children, align }) => (
      <td
        className={cn(
          "border-b border-border/40 px-3 py-1.5 align-top",
          align === "center"
            ? "text-center"
            : align === "right"
              ? "text-right"
              : "text-left",
        )}
      >
        {children}
      </td>
    ),
  }
}

const ASSISTANT_COMPONENTS = buildComponents(false)
const USER_COMPONENTS = buildComponents(true)

// 安全边界：react-markdown 默认 skipHtml、未装 rehype-raw，模型吐的 `<script>` / `<img onerror>` 只当纯文本。
// 链接走 defaultUrlTransform：只放行 http/https/mailto/ircs/xmpp 与相对路径，`javascript:` / `data:` 变空串。

const CODE_SPAN = /(```[\s\S]*?```|`[^`\n]*`)/g

/**
 * `\ce{…}` 落在数学定界符外时补一对 `$`：模型常把化学式裸写在正文里，remark-math 不认这种写法。
 * 逐字符扫描是为了追踪 `$` / `$$` 状态与配对花括号，避免把已有公式或代码里的内容再包一层。
 */
function wrapBareChemistry(text: string): string {
  let out = ""
  let inline = false
  let block = false
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i]
    if (char === "\\" && text[i + 1] === "$") {
      out += "\\$"
      i += 1
      continue
    }
    if (char === "$") {
      if (text[i + 1] === "$") {
        block = !block
        out += "$$"
        i += 1
        continue
      }
      inline = !inline
      out += char
      continue
    }
    if (!inline && !block && text.startsWith("\\ce{", i)) {
      let depth = 0
      let end = -1
      for (let j = i + 3; j < text.length; j += 1) {
        if (text[j] === "{") {
          depth += 1
        } else if (text[j] === "}") {
          depth -= 1
          if (depth === 0) {
            end = j
            break
          }
        }
      }
      if (end > 0) {
        out += `$${text.slice(i, end + 1)}$`
        i = end
        continue
      }
    }
    out += char
  }
  return out
}

/**
 * 把 `\(…\)` / `\[…\]` 统一成 `$…$` / `$$…$$`：多数模型（含 DeepSeek）吐前一种，remark-math 只认后者。
 * 代码段整段跳过，避免把示例里的反斜杠改坏。
 */
function normalizeMath(text: string): string {
  return text
    .split(CODE_SPAN)
    .map((part, index) => {
      if (index % 2 === 1) {
        return part
      }
      return wrapBareChemistry(
        part
          .replace(/\\\[([\s\S]*?)\\\]/g, (_, body: string) => `\n$$\n${body.trim()}\n$$\n`)
          .replace(/\\\(([\s\S]*?)\\\)/g, (_, body: string) => `$${body.trim()}$`),
      )
    })
    .join("")
}

/**
 * 把一段 Markdown 渲染成对话正文；两种 `variant` 只差排版松紧，用户消息同样渲染 Markdown。
 */
export function MarkdownText({
  content,
  variant = "assistant",
}: {
  content: string
  variant?: "assistant" | "user"
}) {
  const compact = variant === "user"
  return (
    <div
      className={cn(
        "min-w-0 break-words",
        compact ? "leading-relaxed" : "text-foreground/90 leading-[1.8]",
        "text-[13.5px]",
      )}
    >
      <Markdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        components={compact ? USER_COMPONENTS : ASSISTANT_COMPONENTS}
      >
        {normalizeMath(content)}
      </Markdown>
    </div>
  )
}
