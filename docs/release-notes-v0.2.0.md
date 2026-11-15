# v0.2.0

一个本地跑得起来的 LLM 应用：对话、知识库、混合检索、带引用的问答、能改文件的 Agent，外加一层网关和一个 React 控制台。这个版本重点是让它可以被别人装走，而不只是在我这台机器上跑。

## 怎么用

下载 `llm-app-lab-0.2.0.zip`，解压，然后：

```bash
cd llm-app-lab-0.2.0
bash start.sh
```

Windows 用 `.\start.ps1`。

脚本会自己建 venv、装依赖、`lab init` 建数据目录和 `.env`、`lab serve` 拉起数据库并起服务。第一次跑会停一步：编辑 `<数据目录>/.env` 填 `LLM_API_KEY`（路径在 `lab init` 的输出里），填好再跑一次就完整了。

只想聊天不要数据库：`bash start.sh --no-db`。

## 这一版新增

**Agent 能动手了**。`POST /v1/agent/chat` 走「决策轮非流式 + 总结轮流式」的循环，SSE 逐帧推工具轨迹。五个内置工具，配上知识库多两个检索工具，配上工作目录多六个文件工具。

**文件工具只能在一个目录里干活**。路径先 `resolve()` 再判包含，符号链接先看原始路径，设备文件挡掉，超过 1 MB 直接拒绝而不是截断，读超过 2000 行会明确说还有多少没显示。威胁模型是「模型给出的路径」不是「恶意程序」，所以没做 OS 级沙箱。

**写操作一律先问人**。写文件、改文件、删文件都要在浏览器上点一次「允许一次」，120 秒没人理按已取消处理。覆盖文件必须回传读文件时拿到的哈希，拦的是「模型读完 → 用户改了一行 → 模型写回」这种静默覆盖。

**MCP 服务器**。stdio 和 Streamable HTTP 两种传输，服务器暴露的工具自动以 `mcp__{服务器}__{工具}` 进工具列表。

**变成了能装的应用**。`pip install` 一个 wheel，前端产物和部署资产都在包里，`lab init` / `lab serve` / `lab doctor` 三条命令。

## 必须单 worker

写操作审批的待审表在进程内存里，SSE 流和「点允许」的请求必须在同一个进程，否则审批永远等不到答复，120 秒后超时。

所以 `lab serve` 钉死单 worker，`lab doctor` 会检查 `WEB_CONCURRENCY`，审批 id 里带进程 pid —— 跨进程答复回 409 而不是静默失败。你自己用 `uvicorn --workers 4` 起的话，只有最后这一道管得到你。

## 验证

1900 多个测试全绿，覆盖率 96%。CI 四个 job：代码检查、Docker 构建、数据库迁移 roundtrip、wheel 打包后干净安装并真发 HTTP 请求验 `/app/` 返回 200。

本包在 WSL 和干净目录实测过：解压 → `./start.sh` → 装依赖 → `lab init` → `lab serve` → `/healthz`、`/app/`、`/v1/models`、静态资源全 200。

## 已知限制

不做工具结果落盘、不做上下文压缩、不做多 worker、不做并行工具执行、`edit_file` 不做模糊匹配、MCP 不支持 `tools/list_changed`、审批超时固定 120 秒。每条的理由和代价写在 README 里。

MCP 的 stdio 传输需要本机有 `node`；数据库用 Docker，`lab serve` 会自己拉。
