"""网页能力的状态端点：前端据此决定「联网搜索」开关是否可用。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from lab.api.auth import require_token
from lab.core.config import Settings, get_settings


class WebStatus(BaseModel):
    """网页能力的可用性与规模上限。"""

    configured: bool = Field(description="是否配置了 WEB_SEARCH_BASE_URL")
    base_url: str | None = Field(default=None, description="SearXNG 地址；未配置为 null")
    search_limit: int = Field(description="对话模式一次搜几条")
    fetch_max_chars: int = Field(description="web_fetch 单页正文上限（字符）")


def register_web_routes(app: FastAPI) -> None:
    """只读入口；要求 `X-API-Token`（与其它 `/v1` 端点一致）。"""

    @app.get(
        "/v1/web/status",
        response_model=WebStatus,
        tags=["web"],
        summary="查询网页搜索是否可用",
        dependencies=[Depends(require_token)],
    )
    async def web_status(
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> WebStatus:
        """未配置 `WEB_SEARCH_BASE_URL` 时 `configured=false`，前端把开关置灰。"""
        return WebStatus(
            configured=settings.web_search_configured,
            base_url=settings.web_search_base_url.strip() or None,
            search_limit=settings.web_search_limit,
            fetch_max_chars=settings.web_fetch_max_chars,
        )
