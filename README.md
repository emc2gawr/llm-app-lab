# llm-app-lab

一个仓库走完 W1–W3：`llm-cli`（命令行）→ FastAPI 服务（HTTP）→ `llm-gateway`（统一网关）。

## 快速开始

    uv sync
    cp .env.example .env      # 填入 DeepSeek API key
    uv run python -m lab.hello "用一句话解释什么是幂等。"

## 进度

| 周 | 内容 | 状态 |
|---|---|---|
| W0 | 环境 + 骨架 + 首次调用 | 进行中 |
| W1 | 类型注解 / asyncio / 日志配置异常 / ruff+mypy+pytest / llm-cli | 未开始 |
| W2 | FastAPI + SSE + 结构化输出 | 未开始 |
| W3 | 重试熔断降级 + token 成本 + Docker + CI | 未开始 |
