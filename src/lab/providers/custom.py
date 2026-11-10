"""设置页二期：运行期创建的自定义 provider。

**复用 `OpenAICompatProvider` 的全部逻辑**，只把三样东西从「类属性」变成「实例属性」：
`name`、`base_url`、`api_key`。请求拼装、响应翻译、异常映射、流式解析一行都不用重写
—— 这正是 W1 把 provider 层做成模板方法的好处：加一个厂商 = 传三个参数。

为什么 `name` 必须是实例属性：`LLMResponse.provider` 与价格表键都用它，
如果所有自定义 provider 都叫 `openai`，账单和日志里就分不清谁是谁了。

为什么密钥可以为空：很多自部署服务（vLLM / Ollama 的 OpenAI 兼容层 / LM Studio）
不校验 Authorization。但还是会发 `Bearer <空>` —— 有些网关是「必须有这个头、
内容不看」，少发反而被拒。
"""

from __future__ import annotations

from lab.core.config import Settings
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.store import ProviderConfig


class CustomProvider(OpenAICompatProvider):
    """按 `ProviderConfig` 构造的 OpenAI 兼容 provider。

    协议字段 `protocol` 目前只有 `openai-chat` 一个取值，所以这里不看它；
    将来加 `anthropic-messages` 时，应该是**另一个类**而不是在这里 if/else ——
    两种协议的事件流格式不同，塞进一个类会让 `parse_stream_chunk` 变成垃圾场。
    """

    def __init__(
        self,
        config: ProviderConfig,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(
            settings,
            base_url=config.base_url,
            # 空串 = 不发密钥有意义的值；`api_key or ...` 在父类里会回落成
            # `.env` 的 LLM_API_KEY，那是**绝对不能**发生的事（等于把我们的
            # DeepSeek key 发给了用户手填的地址）。所以这里显式给一个占位符。
            api_key=config.api_key or "not-required",
        )
        self.name = config.id
        self.provider_id = config.id
        self.protocol = config.protocol
        self.models = list(config.models)


__all__ = ["CustomProvider"]
