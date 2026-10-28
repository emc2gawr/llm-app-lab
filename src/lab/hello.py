"""W1 交付物：最小可运行的 LLM 调用（D3 起接入统一配置 / 日志 / 异常体系）。

跑法：
    uv run python -m lab.hello "用一句话解释什么是幂等。"
"""

from __future__ import annotations

import sys
import time

import httpx

from lab.core.config import get_settings
from lab.core.errors import AppError, ConfigError, ProviderError, ProviderTimeoutError
from lab.core.logging import get_logger, setup_logging


def chat(prompt: str) -> dict:
    """发一次非流式请求，返回原始 JSON。配置全部来自 get_settings()。"""
    settings = get_settings()
    api_key = settings.llm_api_key.get_secret_value()   # SecretStr → 明文，务必这一步
    base_url = settings.llm_base_url.rstrip("/")
    model = settings.llm_model

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        # 默认开思考模式（reasoning_effort=high），显式关掉省耗时和 token
        "thinking": {"type": "disabled"},
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    try:
        with httpx.Client(timeout=settings.timeout_s) as client:
            resp = client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
            resp.raise_for_status()
            return resp.json()
    # 注意顺序：TimeoutException 是 RequestError 的子类，必须先捕获
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError("上游请求超时", detail=str(exc)) from exc
    except httpx.RequestError as exc:
        raise ProviderError("上游连接失败", detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise ProviderError(f"上游返回 {exc.response.status_code}", detail=str(exc)) from exc


def main() -> int:
    try:
        settings = get_settings()
    except Exception as exc:                              # pydantic ValidationError（缺 key/类型错）
        raise ConfigError("配置缺失或非法，请检查 .env", detail=str(exc)) from exc

    setup_logging(settings.log_level)
    log = get_logger(__name__)

    prompt = " ".join(sys.argv[1:]) or "用一句话解释什么是幂等。"

    started = time.perf_counter()
    data = chat(prompt)
    elapsed_ms = (time.perf_counter() - started) * 1000

    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage") or {}

    # ① 主输出（给用户看的回答）走 stdout —— 保留 print，这是对的
    print(content.strip())

    # ② 诊断信息（耗时/token/缓存）走日志，不再用 print
    log.info("model=%s total_tokens=%s elapsed=%.0fms",
             data.get("model"), usage.get("total_tokens"), elapsed_ms)
    hit = usage.get("prompt_cache_hit_tokens")
    miss = usage.get("prompt_cache_miss_tokens")
    if hit is not None or miss is not None:
        log.info("cache hit=%s miss=%s", hit, miss)       # W3 算成本要用，别删
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AppError as exc:                               # 业务异常统一出口
        print(f"出错了：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc