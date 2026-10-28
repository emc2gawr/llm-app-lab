# 进度表

> 每周日更新。规则：只写「可演示的东西」和「可量化的数字」，不写「学了什么」。
> 项目仓库：https://github.com/emc2gawr/llm-app-lab

---

## W0 · 环境与骨架（2026-10-26 完成）

| 项 | 结果 |
|---|---|
| WSL2 | Ubuntu 25.10，`VERSION 2`，distro 落在 `D:\WSL\Ubuntu` |
| 默认用户 | 由 `root` 改为 `dev`（`/etc/wsl.conf` 的 `[user] default=dev`） |
| interop | `appendWindowsPath = false`，避免 Windows 的 python.exe 遮蔽 WSL 命令 |
| Docker | Docker Desktop 已启动，WSL Integration 已接入 Ubuntu |
| 工具链 | uv 0.13.5 / git 2.55 / gh 2.103 / make + build-essential |
| Python | uv 独立 CPython **3.12.15**（系统 3.14 太新，W4 的 torch 生态跟不上） |
| API | DeepSeek 官方，模型 `deepseek-flash`（`thinking` 默认开启，必须显式关掉） |
| 仓库 | `emc2gawr/llm-app-lab`（private） + Profile 仓库 `emc2gawr/emc2gawr` |

### 首次调用基线（W3 成本核算的对照点）

```
prompt=11  completion=13  total=24
cache    : hit=0  miss=11
elapsed  : 640 ms
```

结论：中文约 1 字 ≈ 1 token；`thinking` 关掉后 completion 才是「回复本身」的量级。

---

## W1 · Python 工程化 + 异步

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | 类型注解（`Optional`/`Union`/`Generic`/`Protocol`/`TypedDict`）+ 重构旧脚本 | 完成 | `src/lab/types_demo.py` |
| D2 | `asyncio`（create_task/gather/Semaphore/wait_for）+ httpx 并发 100 请求 benchmark | 完成 | 同步 vs 异步耗时对比 |
| D3 | 日志 + 配置 + 异常体系（`pydantic-settings` / `AppError` 层级 + 错误码） | 完成 | `src/lab/core/` |
| D4 | uv + ruff + mypy + pytest（含 `pytest-asyncio`） | 未开始 | 全绿 |
| D5 | **主任务**：`llm-cli`（3 provider / 超时 / 指数退避重试 / token 统计） | 未开始 | `uv run llm-cli "..."` |
| D6 | 复盘 + 博客 1《asyncio 并发调用 LLM 的 5 个坑》 | 未开始 | 博客链接 |

### W1 周验收

- [ ] `llm-cli` 能对 3 家 provider 发请求，失败自动重试 3 次，打印 token 与耗时
- [ ] `pytest` 至少 3 个测试（正常 / 超时 / 重试）
- [ ] `ruff check` 与 `mypy` 零错误
- [ ] 1 篇博客

---

## 每周复盘

> 模板见 `02-12周学习路径与方法.md` 1.5 节。新的放最上面。

<!--
## W1 复盘（2026-11-01）
- 本周交付：
- 简历新增的一句话：
- 最大的卡点及解决方式：
- 一个 badcase / 失败模式：
- 一个量化数字：
- 下周第一件事：
-->
