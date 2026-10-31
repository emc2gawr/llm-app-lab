"""整个测试套件的环境准备：不依赖开发者本机的 `.env`（hermetic tests）。

为什么需要这个文件：`Settings` 的 `env_file` 指向仓库根的 `.env`，而 `.env` 是
gitignore 的。开发机上它存在，`LLM_API_KEY` 有值，测试全绿；CI 干净机器上没有它，
任何构造 `Settings()` / `get_settings()` 的测试都会炸在

    pydantic_core.ValidationError: 1 validation error for Settings
    LLM_API_KEY  Field required

——第一次上 CI（W3-D5，run 41216789510）就因此红了 8 个测试。那不是 CI 配置错，
是测试悄悄依赖了「开发机上有真实凭据」这个隐藏前提。这里把它显式化。

为什么在 import 期设置而不是用 fixture：
    `get_settings()` 是 `lru_cache` 的，某些模块在 import 阶段就可能构造 `Settings`；
    fixture 要到第一个测试开始才执行，太晚。

为什么用 `setdefault` 而不是直接赋值：
    CI 或开发者显式传进来的环境变量优先级更高（例如临时指向另一个 base url 调试），
    这里只做兜底，不覆盖真实配置。

为什么是 `sk-test-hermetic` 而不是真实 key：
    测试全程用假 httpx / MockProvider，不该有任何一次真实网络调用。这个值一旦被
    打出去，上游会返回 401，测试立刻红——比静默花掉真金白银好。
"""

from __future__ import annotations

import os

# 只兜底必填项。其余字段（LLM_BASE_URL / LLM_MODEL / 超时 / 并发）都有默认值，
# 在这里重复声明只会让「配置默认值改了但测试没跟上」更难发现。
os.environ.setdefault("LLM_API_KEY", "sk-test-hermetic")
