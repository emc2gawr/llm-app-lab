"""W2-D1：FastAPI 应用骨架。

为什么用 `create_app()` 工厂函数，而不是在模块顶层直接 `app = FastAPI()`？
1. 测试可以创建多个互不影响的 app 实例（配合 `dependency_overrides` 换假客户端）；
2. 以后要按环境注入不同配置（dev/prod）时，只改工厂的参数；
3. uvicorn 仍可用 `lab.api.main:app` 启动（模块末尾保留一个默认实例）。

本模块只做一件事：起一个最小可运行的服务，提供 `GET /healthz`。
业务路由 `POST /v1/chat/completions` 在下一个模块加。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

APP_NAME = "llm-app-lab"
APP_VERSION = "0.2.0"


def create_app() -> FastAPI:
    """创建 FastAPI 应用：W2 的路由会逐步注册到这个工厂里。"""
    app = FastAPI(
        title="llm-app-lab API",
        version=APP_VERSION,
        description="把 W1 的 LLMClient 包成 HTTP 服务：非流式 / SSE 流式 / 结构化输出。",
    )

    @app.get("/healthz", tags=["ops"], summary="健康检查")
    def healthz() -> dict[str, Any]:
        """给负载均衡 / 容器探针用：只证明进程活着，不检查上游模型。

        注意：健康检查故意不调用 LLM——否则上游一抖动，K8s 会把整个 Pod 重启。
        """
        return {"status": "ok", "service": APP_NAME, "version": APP_VERSION}

    return app


# uvicorn 的入口：`uv run uvicorn lab.api.main:app --reload`
app = create_app()
