/**
 * 设置抽屉 —— 模型提供商 / MCP 服务器 / 访问令牌（最后这页按需出现）。
 *
 * 为什么把原来的「令牌」面板扩成两页 tabs，而不是新加一个 tab 到左侧导航：
 * 交接文档 §0.3 记过「5 tab 被推翻两次最终 4 页」——左侧那四个是**工作区**
 * （对话 / 检索 / 问答 / 运行），而令牌和提供商都是**配置**，用完就关。
 * 把配置塞进工作区导航会让「我在哪一页」这件事变模糊。
 *
 * **「工作目录」为什么不在设置里**（W8-F2 第二轮改的）：它决定模型能读
 * 哪些文件，而这件事和「发这条消息要不要用工具」是同一个决定，所以在
 * 输入框左下角、只在任务档出现。塞进设置里要用户先想起有这么个抽屉，
 * 而他真正在做的动作是在对话框里打字。
 *
 * 为什么用 Sheet 而不是 Dialog：仓库里没装 `dialog.tsx`（`sheet.tsx` 是基于
 * Radix Dialog 封装的），硬写一个 Dialog 会引入两套并存的无障碍实现。
 *
 * 为什么后端没要求令牌时只剩两页：那时抽屉里是提供商 + MCP，两页的
 * tablist 是有意义的。早前只有提供商一页时连 tablist 都不画 ——
 * 一个撑满宽度的单 tab 看起来像按钮、点了什么都不会发生。
 *
 * 安全边界（交接文档 §7.2）：**访问令牌**只存 `localStorage`，不发往任何第三方；
 * **提供商密钥**只存服务端 `data/providers.json`，永远不回传浏览器（见
 * `features/settings/providers-section.tsx` 的头注释）。两者刻意分开：
 * 前者是「这台浏览器凭什么访问后端」，后者是「后端凭什么访问上游」。
 *
 * 为什么「访问令牌」页会整页消失：
 * `API_TOKEN` 留空时（仓库默认、本地演示的实际状态）`require_token` 直接放行，
 * 这一栏填什么都不影响任何请求。后端通过 `/healthz` 的 `auth_required` 告诉我们
 * 到底要不要 —— 要的时候出现（否则用户 401 之后在界面上找不到地方填），
 * 不要的时候整页不渲染（一个只剩单页的 tablist 是装饰品，用户会去点它）。
 */

import { EyeIcon, EyeOffIcon, KeyRoundIcon, Trash2Icon } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { McpServersSection } from "@/features/settings/mcp-servers-section"
import { ProvidersSection } from "@/features/settings/providers-section"
import { useAppState } from "@/lib/app-state"

export function SettingsSheet() {
  const {
    settingsOpen,
    setSettingsOpen,
    settingsTab,
    setSettingsTab,
    authRequired,
  } = useAppState()

  // 后端不要令牌时「访问令牌」页不存在 —— 别让选中态停在一个不存在的页上。
  // 提供商页永远都在，所以它就是兜底。
  const activeTab =
    settingsTab === "token" && !authRequired ? "providers" : settingsTab

  return (
    <Sheet open={settingsOpen} onOpenChange={setSettingsOpen}>
      <SheetContent
        side="right"
        // 宽度已由 `sheet.tsx` 在中央定义（窄屏全宽、`sm` 起 `w-3/4` 且封顶
        // `max-w-lg`），这里不再用 `!` 覆盖 —— 页面级 `!important` 会让以后
        // 想统一调整抽屉宽度的人必须先去翻每个调用点。
        // gap-0：标题 / tablist / 内容三段各自控间距，不让 content 的 gap-4
        // 和 header 的内边距叠加成两倍留白。
        className="gap-0"
      >
        <SheetHeader className="gap-1 border-b border-border/60 px-4 pt-4 pb-3">
          <SheetTitle className="font-medium text-[15px] tracking-tight">
            设置
          </SheetTitle>
          <SheetDescription className="text-xs leading-relaxed">
            {authRequired
              ? "令牌存在这台浏览器；提供商密钥只存在服务端。"
              : "提供商密钥只存在服务端，不会回传到浏览器。"}
          </SheetDescription>
        </SheetHeader>

        {/* min-h-0 flex-1：让 Tabs 填满 Content 的剩余高度，
            再由每个面板自己滚 —— 否则内容一长整块抽屉会溢出到屏幕外。 */}
        <Tabs
          value={activeTab}
          onValueChange={(next) => {
            // 取值来自我们自己写的 TabTrigger，这里只做一次收窄给 TS 看。
            if (next === "mcp") {
              setSettingsTab("mcp")
              return
            }
            if (next === "token") {
              setSettingsTab(next)
              return
            }
            setSettingsTab("providers")
          }}
          className="min-h-0 flex-1 gap-3 px-4 pt-3 pb-4"
        >
          {/* W8-F2 起永远有「模型提供商」与「MCP 服务器」两页，tablist 不再是
              装饰品；令牌页只在后端要令牌时出现，那时是三页。
              `tabs.tsx` 自己就是药丸分段控件（foreground 透明度阶、激活态
              反白），这里只负责撑满宽度，不再覆盖视觉。 */}
          <TabsList className="w-full shrink-0">
            <TabsTrigger value="providers">模型提供商</TabsTrigger>
            <TabsTrigger value="mcp">MCP 服务器</TabsTrigger>
            {authRequired ? (
              <TabsTrigger value="token">访问令牌</TabsTrigger>
            ) : null}
          </TabsList>

          {authRequired ? (
            <TabsContent
              value="token"
              className="flex min-h-0 flex-1 flex-col overflow-y-auto"
            >
              <TokenPanel />
            </TabsContent>
          ) : null}

          <TabsContent
            value="providers"
            className="min-h-0 flex-1 overflow-y-auto"
          >
            <ProvidersSection />
          </TabsContent>

          <TabsContent value="mcp" className="min-h-0 flex-1 overflow-y-auto">
            <McpServersSection />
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
      {/* 一整块表单，不再套第二层带边框的卡：FieldGroup 的 gap 就是分组依据。 */}
      <FieldGroup className="gap-4">
        <Field className="gap-1.5">
          <FieldLabel htmlFor="api-token" className="text-foreground/80">
            令牌
          </FieldLabel>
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
                revealed
                  ? "font-mono"
                  : "font-mono [-webkit-text-security:disc]"
              }
            />
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground"
              onClick={() => {
                setRevealed((current) => !current)
              }}
              aria-label={revealed ? "隐藏令牌" : "显示令牌"}
            >
              {revealed ? <EyeOffIcon /> : <EyeIcon />}
            </Button>
          </div>
          <FieldDescription className="text-xs leading-relaxed">
            仅保存在当前浏览器，用于访问受保护接口。
          </FieldDescription>
        </Field>

        <Field orientation="horizontal" className="gap-2">
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            onClick={handleClear}
            disabled={token === "" && trimmed === ""}
          >
            <Trash2Icon />
            清除
          </Button>
          <FieldDescription className="text-xs">
            {token ? "已配置" : "未配置"}
          </FieldDescription>
        </Field>
      </FieldGroup>

      <div className="mt-auto flex items-center justify-end gap-2 border-t border-border/60 pt-3">
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          onClick={() => {
            setSettingsOpen(false)
          }}
        >
          取消
        </Button>
        {/* 主动作走 ink 观感：前景色底 + 背景色字，全站唯一的一档"实心"。 */}
        <Button
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          onClick={handleSave}
          disabled={!dirty}
        >
          <KeyRoundIcon />
          保存
        </Button>
      </div>
    </div>
  )
}
