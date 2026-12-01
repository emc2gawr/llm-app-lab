"""可选的 API Token 鉴权：`X-API-Token` + `secrets.compare_digest` 常量时间比较。
`API_TOKEN` 留空 = 完全不校验；用 `Depends` 而非 middleware，不依赖路径白名单。
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Header

from lab.core.config import get_settings
from lab.core.errors import AppError


class AuthError(AppError):
    """token 缺失或不匹配（映射 401）。"""

    code = "unauthorized"


def require_token(x_api_token: Annotated[str | None, Header()] = None) -> None:
    """校验 `X-API-Token` 头；`API_TOKEN` 未配置时直接放行。

    `expected` 是 `SecretStr`，比较前必须 `.get_secret_value()`；`compare_digest` 防时序侧信道。
    """

    expected = get_settings().api_token
    if expected is None:
        # 未配置 = 不校验。这是"零行为变化"的落点，改动前后老用户感觉不到区别。
        return

    if x_api_token is None or not secrets.compare_digest(x_api_token, expected.get_secret_value()):
        raise AuthError(
            "API token 校验失败",
            detail="请在请求头带上 X-API-Token；未配置 API_TOKEN 时不需要鉴权",
        )
