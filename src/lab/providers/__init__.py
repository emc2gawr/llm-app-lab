"""Provider 抽象层：统一请求/响应 + 各厂商实现。"""

from lab.providers.base import BaseProvider, LLMRequest, LLMResponse
from lab.providers.deepseek import DeepSeekProvider
from lab.providers.mock import MockProvider
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.registry import get_provider, parse_model

__all__ = [
    "BaseProvider",
    "DeepSeekProvider",
    "LLMRequest",
    "LLMResponse",
    "MockProvider",
    "OpenAICompatProvider",
    "get_provider",
    "parse_model",
]
