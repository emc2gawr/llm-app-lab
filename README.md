# llm-app-lab

一个仓库走完 W1–W3：`llm-cli`（命令行）→ FastAPI 服务（HTTP）→ `llm-gateway`（统一网关）。

## 快速开始

```bash
uv sync
cp .env.example .env      # 填入 DeepSeek API key

# 命令行调用
uv run llm-cli chat "用一句话解释什么是幂等。"

# 带参数
uv run llm-cli chat "写个快排" --model deepseek/deepseek-flash --temperature 0.3 --max-tokens 200
```

## 结构

```
src/lab/
├── cli.py                 # llm-cli 命令行入口
├── core/
│   ├── config.py          # pydantic-settings 统一配置
│   ├── errors.py          # AppError 异常体系（config/provider/timeout/rate-limit/5xx/connection）
│   ├── logging.py         # 统一日志
│   ├── cost.py            # Usage + estimate_cost（价格表在 data/pricing.json）
│   ├── retry.py           # RetryPolicy + call_with_retry（只重试可重试异常）
│   ├── router.py          # Deployment + CooldownRegistry + FallbackChain
│   └── client.py          # LLMClient：provider + retry + fallback + 成本
└── providers/
    ├── base.py            # LLMRequest / LLMResponse / BaseProvider（2 个抽象方法）
    ├── openai_compat.py   # OpenAI 兼容协议
    ├── deepseek.py        # DeepSeek（继承 OpenAICompatProvider）
    ├── mock.py            # 不联网的测试用 provider
    └── registry.py        # parse_model("provider/model") + 注册表
```

## 常用命令

```bash
uv run pytest -q          # 44 个测试
uv run ruff check .       # 代码检查
uv run mypy src tests     # 类型检查
```

## 进度

| 周 | 内容 | 状态 |
|---|---|---|
| W0 | 环境 + 骨架 + 首次调用 | 完成 |
| W1 | 类型注解 / asyncio / 日志配置异常 / ruff+mypy+pytest / llm-cli | 完成 |
| W2 | FastAPI + SSE + 结构化输出 | 未开始 |
| W3 | 重试熔断降级 + token 成本 + Docker + CI | 未开始 |
