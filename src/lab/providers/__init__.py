"""Provider 抽象层：统一请求/响应 + 各厂商实现。"""

from lab.providers.base import BaseProvider, LLMRequest, LLMResponse
from lab.providers.mock import MockProvider

__all__ = ["BaseProvider", "LLMRequest", "LLMResponse", "MockProvider"]
