"""W2-D1：核心异常 → HTTP 响应的统一映射。

为什么不在每个路由里写 try/except：
- 5 个 except 分支重复写，迟早漏掉一个；
- 统一到 exception handler 之后，D4 加日志、request_id、监控指标只改一个地方。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from lab.core.errors import AppError


class StreamNotImplementedError(AppError):
    """D1 阶段 stream=true 尚未实现：明确返回 501，而不是假装成功。"""

    code = "stream_not_implemented"


# 业务错误码 -> HTTP 状态码。语义对照：
# 502 = 上游（模型服务）出错；504 = 上游超时；429 = 被上游限流；500 = 我们自己配置错
_STATUS_BY_CODE: dict[str, int] = {
    "invalid_request": 422,
    "config_error": 500,
    "provider_error": 502,
    "provider_server_error": 502,
    "provider_connection": 502,
    "provider_timeout": 504,
    "rate_limit": 429,
    "stream_not_implemented": 501,
    "app_error": 500,
}


def error_body(code: str, message: str, detail: Any = None) -> dict[str, Any]:
    """OpenAI 风格错误体：`{"error": {"code", "message", "detail"}}`。"""
    error: dict[str, Any] = {"code": code, "message": message}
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
            content=error_body(exc.code, exc.message, exc.detail),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # exc.errors() 里可能夹着 ValueError 对象，必须先 jsonable_encoder 才能序列化
        return JSONResponse(
            status_code=422,
            content=error_body("invalid_request", "请求参数校验失败", jsonable_encoder(exc.errors())),
        )
