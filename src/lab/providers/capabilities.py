"""provider 协议能力声明：给模型列表/前端一个可读契约。

声明的是**协议层**能力（我们这条请求链路支持什么），不是每个模型的能力；
模型层差异（视觉、思考）不猜，客户端据此决定要不要展示开关。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Final

from lab.providers.store import PROTOCOL_ANTHROPIC, PROTOCOL_OPENAI_CHAT


@dataclass(frozen=True)
class ProviderCapabilities:
    """一条协议支持的能力位。`vision`/`reasoning` 保守为 False：模型层支持与否不猜。"""

    streaming: bool = True
    tools: bool = True
    vision: bool = False
    reasoning: bool = False
    usage: bool = True

    def as_dict(self) -> dict[str, bool]:
        return asdict(self)


DEFAULT_CAPABILITIES: Final[ProviderCapabilities] = ProviderCapabilities()

PROTOCOL_CAPABILITIES: Final[dict[str, ProviderCapabilities]] = {
    PROTOCOL_OPENAI_CHAT: ProviderCapabilities(),
    # Anthropic 的 extended thinking 会回传思考块，能解析；视觉面按模型而定，仍按不声明处理。
    PROTOCOL_ANTHROPIC: ProviderCapabilities(reasoning=True),
}


def capabilities_for(protocol: str) -> ProviderCapabilities:
    """未知协议按最常见的一种声明，和 `build_provider` 的兜底保持一致。"""
    return PROTOCOL_CAPABILITIES.get(protocol, DEFAULT_CAPABILITIES)


__all__ = [
    "DEFAULT_CAPABILITIES",
    "PROTOCOL_CAPABILITIES",
    "ProviderCapabilities",
    "capabilities_for",
]
