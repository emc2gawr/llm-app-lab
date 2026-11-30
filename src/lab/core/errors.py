"""W1-D3：业务异常体系。上层只 catch AppError，就能统一记录 / 降级 / 返回错误码。"""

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

    409 而不是 500：服务本身是健康的，只是**还没配**。前端拿到这个码应该
    直接把人引到设置页，而不是显示一句「服务器错误」。

    也不和 `ConfigError` 合并：`ConfigError` 是「配置写错了」，用户得去**改**；
    这条是「配置还是空的」，用户得去**加**。两种引导完全不同。
    """

    code = "no_model_configured"


class UnknownModelError(AppError):
    """客户端点名了一个不存在（或已被删除）的 `provider/model`。

    单独一个类而不是复用 `ConfigError`：`ConfigError` 的语义是「服务端配置坏了」，
    HTTP 映射到 500；而这条是**调用方给的名字不对**，必须是 422。混用会让
    前端把「你选的模型没了」显示成「服务挂了」，也会让 500 监控里混进用户输入错误。
    """

    code = "unknown_model"


class ConcurrencyLimitError(AppError):
    """本地并发上限已满：请求在队列里等超时，属于「我们自己保护自己」。"""

    code = "concurrency_limit"


class ContextWindowExceeded(ProviderError):
    """上游拒了这次请求：输入超过模型的上下文窗口。

    单独一个类而不是让 `ProviderServerError` 兜住，唯一的原因是**它的处理方式
    完全不同**：5xx 该重试或降级到别的 provider，而超窗重试一百次也不会成功
    —— 同样的输入就是同样超长，换个 provider 也只是把错误换一句话。
    唯一有效的动作是**把历史压短再试**（`lab.agent.compaction`）。

    归在 `ProviderError` 下（而不是 `AppError`）：它确实是上游报的错，
    而且在没开压缩的场景下，让它走 `FallbackChain` 的常规失败处理是对的。

    识别门槛故意定得很低（见 `providers.openai_compat.classify_status`）：
    宁可把一个普通的 400 误判成超窗（代价是多压一次历史，形状正确、无损），
    也不能漏判（代价是整轮对话直接失败）。误判只会让历史提前变短一点。
    """

    code = "context_window_exceeded"


class InvalidWorkingDirectory(AppError):
    """用户提交的工作目录不合法：相对路径、空串、指向文件、无法解析。

    单独建类而不是复用 `ConfigError`：`ConfigError` 在 `api/errors.py` 里映射成
    500（语义是「服务端配置坏了」），而这条是**用户在设置页填错了**，必须是 422。
    混用会让「路径打错了」看起来像「服务挂了」，也会让 500 监控里混进用户输入错误。
    """

    code = "invalid_working_directory"


class WorkingDirectoryNotFound(AppError):
    """用户提交的工作目录不存在。

    404 而不是 422：请求体格式没问题，是「那个东西不存在」。前端拿到 404 可以
    直接说「这个目录不存在，请检查是不是还没创建」，不需要解析文案。
    """

    code = "working_directory_not_found"


class InvalidRagSettings(AppError):
    """用户提交的「向量与精排」设置不合法：provider 取值不认识、候选数越界、模型名为空。

    单独建类而不是复用 `ConfigError`：`ConfigError` 在 `api/errors.py` 里映射成
    500（语义是「服务端配置坏了」），而这条是**用户在设置页填错了**，必须是 422。
    前端已经把这个错误码接在表单的字段级提示上了（`web/src/lib/api.ts` 的
    `ErrorCode`），复用别的码会让提示落不到正确的位置。
    """

    code = "invalid_rag_settings"


class RagSettingsUnavailable(AppError):
    """「向量与精排」设置暂时读不出来（覆盖文件在、但读不了 / 写不进去）。

    503 而不是 500：这不是代码 bug，是**环境问题且可能自己好**
    （权限、磁盘满、另一进程正占着），前端可以照常提示「稍后重试」。
    也不和 `invalid_rag_settings` 合并：那条要用户改输入，这条改输入没用。
    """

    code = "rag_settings_unavailable"
