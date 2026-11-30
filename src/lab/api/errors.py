"""W2-D1：核心异常 → HTTP 响应的统一映射。

为什么不在每个路由里写 try/except：
- 5 个 except 分支重复写，迟早漏掉一个；
- 统一到 exception handler 之后，D4 加日志、request_id、监控指标只改一个地方。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from lab.core.errors import AppError

logger = logging.getLogger(__name__)


class ExtractionError(AppError):
    """模型返回的文本无法解析成 JSON，或不符合调用方给的 schema。"""

    code = "extraction_error"


# 业务错误码 -> HTTP 状态码。语义对照：
# 502 = 上游（模型服务）出错；504 = 上游超时；429 = 被上游限流；500 = 我们自己配置错
_STATUS_BY_CODE: dict[str, int] = {
    "invalid_request": 422,
    # W6.5：客户端没带 / 带错 API_TOKEN。用 401 而不是 422——调用方能靠状态码
    # 直接区分"该补凭据"和"请求体写错了"，不必解析 code 字段。
    "unauthorized": 401,
    "config_error": 500,
    # W12：一个模型都没配（providers.json 为空）。409 而不是 500 —— 服务是健康的，
    # 只是还没配置；前端据这个码直接引导「去设置页添加模型提供商」。
    "no_model_configured": 409,
    # W6.5 二期：客户端 `model` 里点名的 provider 不存在（例如刚被删掉）。
    # 422 而不是 500 —— 这是请求内容的问题，不是服务坏了；也绝不能退回
    # 默认部署，否则等于静默把请求转给另一个厂商。
    "unknown_model": 422,
    "provider_error": 502,
    "provider_server_error": 502,
    "provider_connection": 502,
    "provider_timeout": 504,
    "rate_limit": 429,
    "concurrency_limit": 503,
    # 输入超过模型的上下文窗口。502 而不是 500：这不是服务坏了，是上游拒了
    # 这次输入。对话模式会先自动压缩再重试，所以走到这里说明**压完还是装不下**
    # （通常是单条消息本身就超过窗口）—— 那是客户端能自己解决的事（少带点历史），
    # 报成 internal_error 只会把人引去看日志。
    "context_window_exceeded": 502,
    "extraction_error": 502,
    # W4-D6：解析/清洗/上传/embedding 这几类错误的 HTTP 语义
    "unsupported_format": 415,
    "document_too_large": 413,
    "parse_error": 422,
    "empty_text_layer": 422,
    "encrypted_document": 422,
    "embedding_error": 502,
    "embedding_not_configured": 503,
    "ocr_not_configured": 503,
    # W5：重排失败 502（上游问题）；没配凭据 503（我们的配置问题）
    "rerank_error": 502,
    "rerank_not_configured": 503,
    # W6：同一份文件换了切片参数重灌 —— 409 让调用方知道"换参数得先清库"
    "index_params_mismatch": 409,
    # W6.5 二期：设置页里的自定义 provider。用户填错地址/ID 是 422（请求体问题），
    # 重名是 409，找不到是 404 —— 都不是 500，不该让用户以为服务挂了。
    "invalid_provider": 422,
    "provider_conflict": 409,
    "provider_not_found": 404,
    # W6.5 补 3：按 id 找会话/资源时那条记录不存在。404 而不是 500——这是
    # 「那个东西不存在」，不是服务坏了；也不该 422，因为请求体本身没毛病。
    "conversation_not_found": 404,
    # W8-B2：设置页里的工作目录。相对路径/指向文件/空串是用户输入问题（422），
    # 目录不存在是 404 —— 都不是 500，不该让用户以为服务挂了。
    "invalid_working_directory": 422,
    "working_directory_not_found": 404,
    # W8-F2：设置页里的 MCP 服务器。填错 command/transport 是 422（请求体问题），
    # 重名是 409，找不到是 404 —— 都不是 500。
    "invalid_mcp_server": 422,
    "mcp_server_conflict": 409,
    "mcp_server_not_found": 404,
    # W7 补：知识库删文档时那条记录不存在。理由同上。
    "document_not_found": 404,
    # W8-B3：设置页里的「向量与精排」。provider 取值不认识 / 候选数越界 / 模型名
    # 是空串 —— 都是用户填错了（422）；覆盖文件读不出来是环境问题且可能自己好
    # （503），用户改输入没用。两个码前端都已接好（web/src/lib/api.ts）。
    "invalid_rag_settings": 422,
    "rag_settings_unavailable": 503,
    "app_error": 500,
    "internal_error": 500,
}


def _request_id(request: Request) -> str | None:
    """中间件会把 request_id 放进 scope["state"]，这里统一读取。"""
    return getattr(request.state, "request_id", None)


def error_body(
    code: str,
    message: str,
    detail: Any = None,
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    """统一错误体：`{"error": {"code", "message", "request_id", "detail"}}`。

    `request_id` 是排查线上问题的第一入口：用户截图里的错误响应能直接对上
    服务端日志，不需要再靠时间猜。
    """
    error: dict[str, Any] = {"code": code, "message": message}
    if request_id is not None:
        error["request_id"] = request_id
    if detail is not None:
        error["detail"] = detail
    return {"error": error}


def register_exception_handlers(app: FastAPI) -> None:
    """把异常处理器挂到 app 上，`create_app()` 调用一次即可。"""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        status = _STATUS_BY_CODE.get(exc.code, 500)
        return JSONResponse(
            status_code=status,
            content=error_body(
                exc.code,
                exc.message,
                exc.detail,
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # exc.errors() 里可能夹着 ValueError 对象，必须先 jsonable_encoder 才能序列化
        return JSONResponse(
            status_code=422,
            content=error_body(
                "invalid_request",
                "请求参数校验失败",
                jsonable_encoder(exc.errors()),
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """兜底：未预期异常返回统一 500，不把堆栈/内部细节暴露给客户端。"""
        request_id = _request_id(request)
        logger.exception("未捕获异常 request_id=%s", request_id)
        return JSONResponse(
            status_code=500,
            content=error_body(
                "internal_error",
                "服务内部错误",
                request_id=request_id,
            ),
        )
