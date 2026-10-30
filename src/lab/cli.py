"""W1-D5：llm-cli 命令行入口。

用法：
    uv run llm-cli chat "用一句话解释什么是幂等"
    uv run llm-cli chat "写个快排" --model deepseek/deepseek-flash --temperature 0.3 --max-tokens 200
"""

from __future__ import annotations

import argparse
import sys

from lab.core.client import LLMClient
from lab.core.config import get_settings
from lab.core.cost import format_cost
from lab.core.errors import AppError
from lab.core.router import Deployment
from lab.providers.registry import get_provider


def _build_client(model: str | None) -> LLMClient:
    """默认读 .env；指定 --model 时构造单 deployment 客户端。"""
    if model is None:
        return LLMClient.from_env()

    settings = get_settings()
    normalized = model if "/" in model else f"deepseek/{model}"
    return LLMClient(
        [Deployment(get_provider(normalized, settings), normalized)],
        settings=settings,
    )


def _run_chat(args: argparse.Namespace) -> int:
    try:
        client = _build_client(args.model)
        response = client.complete(
            " ".join(args.prompt),
            temperature=args.temperature,
            max_tokens=args.max_tokens,
        )
    except AppError as exc:
        print(f"出错了：{exc}", file=sys.stderr)
        return 1

    # 主输出只走 stdout，方便管道；诊断信息走 stderr
    print(response.content.strip())
    print(
        f"[{response.provider}] model={response.model} "
        f"tokens={response.usage.total_tokens} cost={format_cost(response.cost_usd)} "
        f"latency={response.latency_ms}ms",
        file=sys.stderr,
    )
    print(client.summary(), file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="llm-cli", description="多 provider LLM 命令行工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    chat = subparsers.add_parser("chat", help="发一次对话")
    chat.add_argument("prompt", nargs="+", help="用户消息")
    chat.add_argument("--model", default=None, help="模型全名，如 deepseek/deepseek-flash")
    chat.add_argument("--temperature", type=float, default=0.7)
    chat.add_argument("--max-tokens", type=int, default=None)
    chat.set_defaults(func=_run_chat)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
