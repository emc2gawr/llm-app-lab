"""W0 交付物：最小可运行的 LLM 调用。

刻意不引入框架、不做重试、不做 provider 抽象——那些是 W1-D2~D5 的事。
这一步只回答一个问题：**我能不能稳定地对模型说一句话，并拿到回复和用量？**

跑法：
    uv run python -m lab.hello "用一句话解释什么是幂等。"
"""

from __future__ import annotations

import os
import sys
import time

import httpx
from dotenv import load_dotenv

# 读取项目根目录下的 .env；必须在取 os.getenv 之前调用。
load_dotenv()

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"


def chat(prompt: str, *, timeout: float = 30.0) -> dict:
    """发一次非流式请求，返回原始 JSON。

    DeepSeek 是 OpenAI 兼容协议：换 base_url / model / key 就能切到别家。
    """
    base_url = os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", DEFAULT_MODEL)

    if not api_key or api_key.startswith("sk-替换"):
        raise SystemExit(
            "缺少 LLM_API_KEY。请先 `cp .env.example .env`，再把真实 key 填进 .env。"
        )

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        # 默认是开思考模式的（reasoning_effort=high），
        # 这里显式关掉，否则耗时和 token 都会明显偏高。
        "thinking": {"type": "disabled"},
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    with httpx.Client(timeout=timeout) as client:
        resp = client.post(
            f"{base_url}/chat/completions",
            json=payload,
            headers=headers,
        )
        resp.raise_for_status()
        return resp.json()


def main() -> int:
    prompt = " ".join(sys.argv[1:]) or "用一句话解释什么是幂等。"

    started = time.perf_counter()
    data = chat(prompt)
    elapsed_ms = (time.perf_counter() - started) * 1000

    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage") or {}

    print(content.strip())
    print("-" * 52)
    print(f"model    : {data.get('model')}")
    print(
        "tokens   : "
        f"prompt={usage.get('prompt_tokens')} "
        f"completion={usage.get('completion_tokens')} "
        f"total={usage.get('total_tokens')}"
    )
    # 上下文缓存命中统计：W3 算成本要用，别删。
    hit = usage.get("prompt_cache_hit_tokens")
    miss = usage.get("prompt_cache_miss_tokens")
    if hit is not None or miss is not None:
        print(f"cache    : hit={hit} miss={miss}")
    print(f"elapsed  : {elapsed_ms:.0f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
