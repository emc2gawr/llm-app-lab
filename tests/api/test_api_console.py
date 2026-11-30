"""P0：`/console` 静态入口的 HTTP 契约。

控制台（网关管理台）是第二个独立前端入口：`web/console.html` +
`vite.console.config.ts` 产出 `web/dist-console`，由 `create_app` 挂在 `/console`。
它必须满足和 `/app` 同样的三条性质，缺一条都是回归：

1. **产物不在也不炸**：CI 里没有 `dist-console`，`create_app()` 照样起得来，
   `/console/` 退化成普通 404（而不是启动时抛异常）。
2. **挂在 `/console` 而不是根**：`GET /` 仍然逐字节是 `page.py` 的 `INDEX_HTML`，
   两个前端不能互相顶掉（`test_api_web.py` 的 `test_index_route_is_untouched` 钉住）。
3. **不进 OpenAPI**：`app.mount` 是 ASGI 挂载，不该变成文档里的路径 ——
   paths / ops 数量必须还是 32 / 43，否则前端通道会被算进后端契约。

用 `tmp_path` 造假产物而不是依赖仓库里真实的 `web/dist-console`：测试不该因为
「前端构建了没有」而红绿翻转。真实产物由发布链与真机验收验。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from lab.api import main as main_module
from lab.api.main import create_app
from lab.core.config import get_settings

_INDEX = "<!doctype html><html><body><div id='root'>console</div></body></html>"


def _make_dist(root: Path) -> Path:
    """造一个最小可用产物：index.html + 一个 assets 下的 js。"""
    dist = root / "dist-console"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(_INDEX, encoding="utf-8")
    (dist / "assets" / "index.js").write_text("console.log('console')\n", encoding="utf-8")
    return dist


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """`get_settings()` 是 `lru_cache` 的：改了环境变量要 clear，用完再 clear 一次。

    不 clear 时新环境变量读不到；结束不 clear 则会把 `CONSOLE_DIST` 污染给后面的用例，
    让它们莫名其妙地开始挂载某个临时目录。
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_missing_dist_does_not_break_app(tmp_path: Path) -> None:
    """产物目录不存在时 `create_app` 正常返回，`/console/` 就是普通 404。

    真实场景是 CI 和 `pytest`：仓库里没有 `web/dist-console`。
    """
    client = TestClient(create_app(console_dist=tmp_path / "nope"))

    assert client.get("/healthz").status_code == 200
    assert client.get("/console/").status_code == 404
    assert client.get("/console").status_code == 404


def test_empty_dist_is_treated_as_missing(tmp_path: Path) -> None:
    """目录在、但没有 `index.html`（构建中断）时不当成可用产物。

    只有 `is_dir()` 一项判断不够：半截构建挂上去后 `/console/` 404 而 `/healthz` 200，
    排查起来比「没挂」更费劲。
    """
    dist = tmp_path / "dist-console"
    dist.mkdir()

    client = TestClient(create_app(console_dist=dist))

    assert client.get("/console/").status_code == 404


def test_dist_is_mounted_at_console(tmp_path: Path) -> None:
    """产物存在时 `/console/` 返回 index.html，`/console/assets/*.js` 也能取到。"""
    dist = _make_dist(tmp_path)
    client = TestClient(create_app(console_dist=dist))

    index = client.get("/console/")
    assert index.status_code == 200
    assert "console" in index.text

    asset = client.get("/console/assets/index.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text


def test_bare_console_redirects_to_slash(tmp_path: Path) -> None:
    """裸 `/console` 由 `StaticFiles(html=True)` 307 到 `/console/`。

    真机上用户手打 `/console` 很常见；这一跳没了就是 404，而 `/console/` 又能开，
    现场看起来像「地址对了是好的、对了又不对」。
    """
    client = TestClient(create_app(console_dist=_make_dist(tmp_path)))

    response = client.get("/console", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"].endswith("/console/")


def test_mount_does_not_leak_into_openapi(tmp_path: Path) -> None:
    """挂载不改变后端契约：`/console` 不在 paths 里，32 paths / 43 ops 不变。"""
    client = TestClient(create_app(console_dist=_make_dist(tmp_path)))

    schema = client.get("/openapi.json").json()

    assert "/console" not in schema["paths"]
    assert len(schema["paths"]) == 32
    assert sum(len(ops) for ops in schema["paths"].values()) == 43


def test_console_dist_env_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`CONSOLE_DIST` 环境变量（容器里由 Dockerfile 的 ENV 指定）能真的挂上。"""
    dist = _make_dist(tmp_path)
    monkeypatch.setenv("CONSOLE_DIST", str(dist))
    get_settings.cache_clear()

    client = TestClient(create_app())

    assert client.get("/console/").status_code == 200


def test_empty_console_dist_env_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CONSOLE_DIST=`（空串）必须归一成 None。

    不归一的话 pydantic 会把它转成 `Path(".")`，`is_dir()` 返回 True，
    然后去当前工作目录里找 index.html —— 和 `WEB_DIST=` 那个坑是同一类。
    """
    monkeypatch.setenv("CONSOLE_DIST", "")
    get_settings.cache_clear()

    assert get_settings().console_dist is None


def test_falls_back_to_paths_console_assets_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """什么都没配时，第三级回退必须走 `lab.paths.console_assets_dir()`。

    这条链错了的表现是最难查的那种：装完 wheel 后 `/console/` 404，`/healthz` 却 200。
    把 `main_module` 的 `get_settings` / `console_assets_dir` 换掉而不是设环境变量：
    后者依赖开发机 `.env` 里恰好没配 `CONSOLE_DIST`，换台机器就可能翻成绿。
    """
    dist = _make_dist(tmp_path)
    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(web_dist=None, console_dist=None, api_token=None),
    )
    monkeypatch.setattr(main_module, "console_assets_dir", lambda: dist)

    client = TestClient(create_app(console_dist=None))

    assert client.get("/console/").status_code == 200
    assert "console" in client.get("/console/").text
