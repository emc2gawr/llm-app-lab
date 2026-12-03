"""业务异常体系：上层只 catch AppError，就能统一记录 / 降级 / 返回错误码。"""

from __future__ import annotations


class AppError(Exception):
    """所有业务异常的基类：带 code，方便上层按类型处理。"""

    code = "app_error"

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    def __str__(self) -> str:
        base = f"[{self.code}] {self.message}"
        return f"{base} | {self.detail}" if self.detail else base


class ConfigError(AppError):
    """配置缺失 / 非法。"""

    code = "config_error"


class ProviderError(AppError):
    """上游模型服务出错（可带 provider 名）。"""

    code = "provider_error"


class ProviderServerError(ProviderError):
    """上游 5xx（可重试）。"""

    code = "provider_server_error"


class ProviderConnectionError(ProviderError):
    """上游连接失败：SSL EOF / connection reset（可重试）。"""

    code = "provider_connection"


class ProviderTimeoutError(ProviderError):
    """上游超时（自定义，别和内置 TimeoutError 混）。"""

    code = "provider_timeout"


class RateLimitError(ProviderError):
    """上游限流。"""

    code = "rate_limit"


class NoModelConfiguredError(AppError):
    """一个模型都没配：`data/providers.json` 里没有任何 provider 或模型。

    409 而不是 500：服务健康，只是还没配，前端应把人引到设置页；也不与 ConfigError 合并
    —— 那是「写错了要去改」，这条是「还是空的要去加」。
    """

    code = "no_model_configured"


class UnknownModelError(AppError):
    """客户端点名了不存在（或已被删除）的 `provider/model`。

    必须是 422：这是调用方给的名字不对，不是服务端配置坏了（500）。
    """

    code = "unknown_model"


class ConcurrencyLimitError(AppError):
    """本地并发上限已满：请求在队列里等超时，属于「我们自己保护自己」。"""

    code = "concurrency_limit"


class ContextBudgetExceeded(AppError):
    """本地预算检查拒了这次请求：prompt + 预留回复超过上下文窗口。

    400 而不是 502：还没发给上游，调用方少带点历史就能过。
    """

    code = "context_budget_exceeded"


class ContextWindowExceeded(ProviderError):
    """上游拒了这次请求：输入超过模型的上下文窗口。

    重试/换 provider 都不会成功，只能把历史压短（`lab.agent.compaction`）；归在 `ProviderError` 下，未开压缩时仍走 `FallbackChain`；识别门槛故意低：误判多压一次，漏判整轮失败。
    """

    code = "context_window_exceeded"


class InvalidWorkingDirectory(AppError):
    """用户提交的工作目录不合法：相对路径、空串、指向文件、无法解析。

    必须是 422（用户在设置页填错了），不能复用映射到 500 的 `ConfigError`。
    """

    code = "invalid_working_directory"


class WorkingDirectoryNotFound(AppError):
    """用户提交的工作目录不存在。

    404 而不是 422：请求体格式没问题，是「那个东西不存在」。
    """

    code = "working_directory_not_found"


class InvalidRagSettings(AppError):
    """用户提交的「向量与精排」设置不合法：provider 取值不认识、候选数越界、模型名为空。

    必须是 422；前端按这个错误码做表单字段级提示（`web/src/lib/api.ts` 的 `ErrorCode`）。
    """

    code = "invalid_rag_settings"


class RagSettingsUnavailable(AppError):
    """「向量与精排」设置暂时读不出来（覆盖文件存在但读写失败）。

    503 而不是 500：这是环境问题（权限、磁盘满、文件被占用）且可能自己好，改输入没用。
    """

    code = "rag_settings_unavailable"


class ReindexConflict(AppError):
    """重建索引的请求与当前任务状态冲突（已在跑 / 没在跑）。

    409：请求本身没毛病，等一等或换个动作就行，不是 500。
    """

    code = "reindex_conflict"


class WebSearchNotConfigured(AppError):
    """请求开了网页搜索，但服务端没有 `WEB_SEARCH_BASE_URL`。

    409：服务是健康的，只是没法搜；前端据这个码把开关置灰并引导配置。
    """

    code = "web_search_unavailable"
