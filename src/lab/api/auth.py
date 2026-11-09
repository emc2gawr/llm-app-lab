"""W6.5-D1：可选的 API Token 鉴权。

为什么是"可选"而不是默认开：
这个服务首先是课程作业的一个本地演示，`docker compose up` 之后直接打开页面就该能用。
强制鉴权会让"clone 下来跑一遍"多出一道配密钥的步骤，而它保护的是 `127.0.0.1:8000`
上的一个演示接口——收益和摩擦不成比例。所以设计成：`API_TOKEN` 留空 = 完全不校验，
现有行为一个字节都不变；填了才校验。

为什么用 `Depends` 而不是 middleware：
middleware 在路由匹配之前执行，没法按路径区分"要不要保护"。真的用 middleware 就得
在里面写一张路径白名单——`/healthz` 要放过（Dockerfile 的 HEALTHCHECK 靠它，
被 401 掉容器会被反复重启）、`/metrics` 要放过（Prometheus 抓不到就整块监控瞎掉）、
`/` 和 `/app` 要放过（否则浏览器打开页面先弹一个 401）。白名单写错了就是线上事故，
而 `Depends` 只在声明它的路由上生效，"忘记加"的后果是少保护一个接口，"写错白名单"
的后果是整个服务不可用——前者的爆炸半径小得多，也更容易在 review 时看出来。

为什么用 `secrets.compare_digest` 而不是 `==`：
字符串 `==` 是短路的，比较到第一个不同的字符就返回。攻击者能靠响应时间差逐字节
试出正确 token（时序侧信道）。`compare_digest` 的耗时与内容无关，代价只是可读性差一点。
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Header

from lab.core.config import get_settings
from lab.core.errors import AppError


class AuthError(AppError):
    """token 缺失或不匹配。

    单独一个类而不是复用 `ConfigError`/`ProviderError`：前者的语义是"服务端配置坏了"，
    后者是"上游模型挂了"，都不该出现在"客户端没带对 token"这个场景里。
    """

    code = "unauthorized"


def require_token(x_api_token: Annotated[str | None, Header()] = None) -> None:
    """校验 `X-API-Token` 头；`API_TOKEN` 未配置时直接放行。

    用 `Annotated[..., Header()]` 而不是自己 `request.headers.get(...)`：FastAPI 会把
    这个头写进 OpenAPI 文档，前端在 `/docs` 里能直接看到要传什么，
    也省掉手工解析大小写不敏感的头名。

    `expected` 是 `SecretStr`，比较前必须 `.get_secret_value()` 取出原文——
    直接拿 `SecretStr` 和 `str` 比较永远不相等，而且 `SecretStr.__str__` 返回
    `'**********'`，那种 bug 在日志里看不出来。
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
