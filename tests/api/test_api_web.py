"""W6.5：`/app` 静态挂载 —— 前端产物存在时挂载，不存在时静默跳过。

这个文件守着三条不变量：

1. **没有 `web/dist` 时不能炸**：CI 的 check job 里没有前端产物，`StaticFiles` 在目录
   不存在时构造即抛 `RuntimeError`。所以 `create_app()` 必须先判断再挂载。
2. **有产物时 `/app/` 真的能拿到 index.html**，而且子资源（`assets/*.js`）也能取到。
3. **`GET /` 永远是老的单页演示页**，一个字节都不变。前三周的作业、`test_api_page.py`
   和 `test_page_rag.py` 都按这个假设写的；前端只是"多一个入口"，不是"换掉入口"。

用 `tmp_path` 造一个假 dist 而不是依赖仓库里真实的 `web/dist`：
测试不该因为"前端构建了没有"而红绿翻转。真实产物由 e2e 冒烟脚本验。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.page import INDEX_HTML

_INDEX = "<!doctype html><html><body><div id='root'>spa</div></body></html>"


def _make_dist(root: Path) -> Path:
    """造一个最小可用产物：index.html + 一个 assets 下的 js。"""
    dist = root / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(_INDEX, encoding="utf-8")
    (dist / "assets" / "index.js").write_text("console.log('spa')\n", encoding="utf-8")
    return dist


def test_missing_dist_does_not_break_app(tmp_path: Path) -> None:
    """产物目录不存在时 `create_app` 正常返回，`/app` 就是普通 404。

    这条用例的真实场景是 CI：仓库里没有 `web/dist`，但 `create_app()` 照样得能起来。
    """
    client = TestClient(create_app(web_dist=tmp_path / "nope"))

    assert client.get("/healthz").status_code == 200
    assert client.get("/app/").status_code == 404
    assert client.get("/app").status_code == 404


def test_empty_dist_is_treated_as_missing(tmp_path: Path) -> None:
    """目录在、但没有 `index.html`（构建中断）时不当成可用产物。

    只有 `is_dir()` 一项判断是不够的：半截构建留下的空目录挂上去后
    `/app/` 会 404 而 `/healthz` 是 200，排查起来比"没挂"更费劲。
    """
    dist = tmp_path / "dist"
    dist.mkdir()

    client = TestClient(create_app(web_dist=dist))

    assert client.get("/app/").status_code == 404


def test_dist_is_mounted_at_app(tmp_path: Path) -> None:
    """产物存在时 `/app/` 返回 index.html，`/app/assets/*.js` 也能取到。"""
    dist = _make_dist(tmp_path)
    client = TestClient(create_app(web_dist=dist))

    index = client.get("/app/")
    assert index.status_code == 200
    assert "spa" in index.text

    asset = client.get("/app/assets/index.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text


def test_index_route_is_untouched(tmp_path: Path) -> None:
    """挂了前端之后，`GET /` 仍然是 `page.py` 的 INDEX_HTML，逐字节一致。

    这是"后端不依赖前端也能用"的物理保证：删掉 `web/` 目录、删掉挂载那一行，
    服务退化成一个纯后端演示页，而不是变成 404。
    """
    dist = _make_dist(tmp_path)
    client = TestClient(create_app(web_dist=dist))

    response = client.get("/")

    assert response.status_code == 200
    assert response.text == INDEX_HTML


def test_path_traversal_is_blocked(tmp_path: Path) -> None:
    """`/app/../` 不能读到 dist 目录之外的文件。

    这条不是在测我们自己的代码，而是在钉住"用 `StaticFiles` 而不是手写
    `@app.get('/app/{path:path}')`"这个决定 —— 手写那种写法的经典漏洞就是路径穿越。
    """
    dist = _make_dist(tmp_path)
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")
    client = TestClient(create_app(web_dist=dist))

    response = client.get("/app/../secret.txt")

    assert "top-secret" not in response.text
