"use client"

/**
 * 对话正文的 Markdown 渲染（对话档与任务档共用）。
 *
 * ## 为什么引了依赖
 *
 * 改之前正文是 `whitespace-pre-wrap` 的纯文本：模型写的列表、代码块、表格、
 * 表格对齐全变成一坨原文，`**加粗**` 连星号一起显示。自己写解析器要处理
 * 围栏代码、GFM 表格、嵌套列表，还有流式期间**未闭合**的 ``` —— 成本远超
 * 用一个成熟解析器。用户为此明确豁免了「0 新依赖」这条验收门槛（DESIGN.md §10）。
 *
 * ## 安全边界
 *
 * 三个依赖只做「文本 → React 元素」，全程没有 `dangerouslySetInnerHTML`：
 *
 * - `react-markdown` 默认 `skipHtml` 为真，且没装 `rehype-raw`，所以模型吐的
 *   `<script>` / `<img onerror>` 一律当**纯文本**显示，不会进 DOM。
 * - 链接走它默认的 `defaultUrlTransform`：只放行 `http:` / `https:` / `mailto:`
 *   / `ircs:` / `xmpp:` 与相对路径，`javascript:`、`data:`、`vbscript:` 全部
 *   替换成空串（`href=""` 等于不可点）。
 *
 * ## 为什么用 remark-breaks
 *
 * 改渲染前用户消息是 `whitespace-pre-wrap`，模型写「第一行\n第二行」看到的是
 * 两行。CommonMark 会把单个换行当空格合并，不补这一条就成了**观感退步**。
 * 注意它只影响段内换行，不影响代码块与表格。
 *
 * ## 视觉
 *
 * 不复用浏览器默认样式：DESIGN.md 规则 3 要求层级靠字号与颜色而不是粗体，
 * 所以 `**加粗**` 落到 `font-medium`、标题落到字号分档，整个文件没有一处
 * `font-semibold` / `font-bold`。圆角只用规则 4 的四档（行内码与代码块用
 * `rounded-lg` / `rounded-xl`，任务列表的勾选框用 `rounded-lg` 的小尺寸观感）。
 *
 * 代码块不做语法高亮（没引 shiki）—— 只给等宽字体、语言标签和复制按钮。
 */

import { isValidElement, type ReactNode } from "react"
import Markdown, { type Components } from "react-markdown"
import remarkBreaks from "remark-breaks"
import remarkGfm from "remark-gfm"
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
 * `remark-gfm`：表格、删除线、任务列表、自动链接。
 * `remark-breaks`：段内单个换行渲染成 `<br>`（见文件头注释）。
 *
 * 放模块级常量而不是每次渲染新建 —— `react-markdown` 会把数组身份当
 * 配置变化，每帧新建一个数组会让它每帧重跑插件初始化。
 */
const REMARK_PLUGINS = [remarkGfm, remarkBreaks]

const LANGUAGE_PATTERN = /language-([\w+#.-]+)/

/** React 子节点里的纯文本。代码块的内容走这条路取，不依赖 hast 类型。 */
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
 * 围栏代码块：头部一条（语言 + 复制），正文横向滚动。
 *
 * 结构照搬 `terminal-block.tsx` / `code-diff.tsx` 的范式（同一套
 * `codeScroll` + `codeSurface`），差别只有底色用 `field` 那一档 —— 代码块是
 * 纸内部的嵌入块，规则 2 明确把代码块划在 `field` 档。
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
 * 一套组件映射。`compact` 是用户气泡里那份：气泡本身只有 14px 内边距，
 * 段落和大标题按正文那套外间距会把气泡撑得很空。
 */
function buildComponents(compact: boolean): Components {
  const blockGap = compact ? "my-2" : "my-3"
  // 列表项里的 `<p>`（loose list）会额外撑高，收掉首尾。
  const inBlock = "[&>p:first-child]:mt-0 [&>p:last-child]:mb-0"

  return {
    // 段落之间给间距；首尾交给容器（`flex gap-2` 那一层）管，否则气泡或
    // 正文顶部会凭空多出一段空白。
    p: ({ children }) => (
      <p className={cn(blockGap, "first:mt-0 last:mb-0")}>{children}</p>
    ),

    // 标题：只调字号，不调字重（规则 3）。尺寸比正文 13.5px 略大即可 ——
    // 这里是窄列对话，`text-2xl` 那种会把版面撕开。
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

    // 强调：模型用 `**粗**` 标关键结论，浏览器默认 700 权重在这套语言里
    // 等于"第三档字重"，所以压到 `font-medium` + 提亮。斜体保留原生。
    strong: ({ children }) => (
      <strong className="font-medium text-foreground">{children}</strong>
    ),
    em: ({ children }) => <em className="italic">{children}</em>,
    del: ({ children }) => (
      <del className="text-muted-foreground line-through">{children}</del>
    ),

    // 链接：不加下划线外的任何装饰色（规则 5 说颜色只标状态）。外链一律
    // 新窗口；`noopener` 是必须的，否则新页面能用 `window.opener` 反向导航。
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

    // 列表：`pl-5` 是给 marker 留的位置。
    //
    // 任务列表的 `list-none` **不能**加在这里。GFM 会给整个 `<ul>` 加
    // `contains-task-list`，而混排列表（普通项 + 任务项）里整表关掉 marker
    // 会把普通项的圆点一起吃没 —— 这个 bug 就是真机截图才发现的。判据必须
    // 下沉到 `<li>`：`task-list-item` 才是那个带勾选框的条目。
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
          // 带勾选框的条目不要圆点（见上面 `ul` 的注释）。
          className?.includes("task-list-item") ? "list-none" : undefined,
          className,
        )}
      >
        {children}
      </li>
    ),
    // 任务列表的勾选框：原生 `<input disabled checked>` 在这套语言里观感突兀，
    // 而且 `checked` 不带 `onChange` 会让 React 打只读警告，所以自己画一个。
    // 语义上不动 —— 它是 disabled 的展示件，没有可交互性，故 `aria-hidden`，
    // 状态由条目文字本身传达。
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

    // 行内码：`rounded-lg` 是规则 4 的小徽标档；`0.88em` 是为了不破坏行距
    // （等宽字体在同一字号下显得更大）。
    code: ({ children, className }) =>
      className?.includes("language-") ? (
        <code className="font-mono text-[0.9em]">{children}</code>
      ) : (
        <code className="rounded-lg bg-foreground/[0.06] px-[0.35em] py-[0.15em] font-mono text-[0.88em] break-words dark:bg-foreground/[0.1]">
          {children}
        </code>
      ),
    // 围栏代码整体接管：拿 `children` 里的纯文本自己排版，不复用它的
    // `<pre>`（否则会在代码块里再套一层滚动容器）。
    pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,

    // 表格：窄列里横向滚动，不压缩内容。`w-max min-w-full` 让短表格铺满、
    // 长表格按内容宽度溢出。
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

/**
 * 把一段 Markdown 渲染成对话正文。
 *
 * 两种 `variant` 只差在排版松紧与几处颜色，组件映射是同一套 —— 用户也会贴
 * 代码块和列表（对话档里贴报错是最常见的用法），所以两条链路都要渲染，
 * 不存在"用户消息只当纯文本"的简化。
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
        components={compact ? USER_COMPONENTS : ASSISTANT_COMPONENTS}
      >
        {content}
      </Markdown>
    </div>
  )
}
