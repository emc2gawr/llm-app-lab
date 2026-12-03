"""核心异常 → HTTP 响应的统一映射，由 `register_exception_handlers()` 集中注册。"""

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


# 业务错误码 -> HTTP 状态码：502 上游出错 / 504 上游超时 / 429 被上游限流 / 500 我们配置错。
_STATUS_BY_CODE: dict[str, int] = {
    "invalid_request": 422,
    # 401 而不是 422：调用方能靠状态码直接区分「该补凭据」和「请求体写错了」。
    "unauthorized": 401,
    "config_error": 500,
    # 409 而不是 500：服务是健康的，只是还没配置；前端据这个码引导去设置页。
    "no_model_configured": 409,
    # 请求点名的 provider 不存在（422，不是 500）；绝不能退回默认部署 —— 那等于静默换厂商。
    "unknown_model": 422,
    "provider_error": 502,
    "provider_server_error": 502,
    "provider_connection": 502,
    "provider_timeout": 504,
    "rate_limit": 429,
    "concurrency_limit": 503,
    # 本地预算拒的：调用方少带历史就能过（400），不是上游坏了。
    "context_budget_exceeded": 400,
    # 502：上游拒了这次输入，不是服务坏了。走到这里说明压完还是装不下 ——
    # 客户端能自己解决（少带点历史），报 internal_error 只会把人引去看日志。
    "context_window_exceeded": 502,
    # 模型两次都没返回正文（推理模型把额度烧在思考上）：上游语义，502；
    # 绝不能回 200 空答案 —— 前端会把它显示成「依据不足」，用户就找不到真正原因。
    "empty_answer": 502,
    "extraction_error": 502,
    # 解析/清洗/上传/embedding 这几类错误的 HTTP 语义：
    "unsupported_format": 415,
    "document_too_large": 413,
    "parse_error": 422,
    "empty_text_layer": 422,
    "encrypted_document": 422,
    "embedding_error": 502,
    "embedding_not_configured": 503,
    "ocr_not_configured": 503,
    # 重排失败 502（上游问题）；没配凭据 503（我们的配置问题）。
    "rerank_error": 502,
    "rerank_not_configured": 503,
    # 同一份文件换了切片参数重灌 → 409，让调用方知道「换参数得先清库」。
    "index_params_mismatch": 409,
    # 开了网页搜索但服务端没配 SearXNG：409，前端把开关置灰并引导配置。
    "web_search_unavailable": 409,
    # 用户填错地址/ID 是 422，重名 409，找不到 404 —— 都不是 500。
    "invalid_provider": 422,
    "provider_conflict": 409,
    "provider_not_found": 404,
    # 记录不存在：404（请求体本身没毛病，不该 422），也不是服务坏了。
    "conversation_not_found": 404,
    # 工作目录：相对路径/指向文件/空串 422，目录不存在 404；都不是 500。
    "invalid_working_directory": 422,
    "working_directory_not_found": 404,
    # MCP 服务器：填错 command/transport 422，重名 409，找不到 404；都不是 500。
    "invalid_mcp_server": 422,
    "mcp_server_conflict": 409,
    "mcp_server_not_found": 404,
    # 知识库删文档时那条记录不存在 → 404，理由同上。
    "document_not_found": 404,
    # provider 取值不认识 / 候选数越界 / 模型名空串 → 422；覆盖文件读不出来是环境
    # 问题且可能自己好 → 503。两个码前端都已接好（web/src/lib/api.ts）。
    "invalid_rag_settings": 422,
    "rag_settings_unavailable": 503,
    # 重建索引与当前任务状态冲突（已在跑 / 没在跑）→ 409：等一等或换个动作，不是服务坏了。
    "reindex_conflict": 409,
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
    """统一错误体：`{"error": {"code", "message", "request_id", "detail"}}`。"""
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
