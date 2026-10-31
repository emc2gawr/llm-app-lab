"""版本号一致性：pyproject 与 API 暴露的 APP_VERSION 必须是同一个数。

为什么需要这条测试：W1 发布时 pyproject 写 0.1.0、W3 加能力时改了
`api.main.APP_VERSION` 却忘了同步 pyproject，导致 `/healthz` 说 0.2.0、
包元数据说 0.1.0。两个数字散落在两处就一定会漂移，让测试来钉住。
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from lab.api.main import APP_VERSION

_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_app_version_matches_pyproject() -> None:
    with _PYPROJECT.open("rb") as f:
        project_version = tomllib.load(f)["project"]["version"]

    assert APP_VERSION == project_version
