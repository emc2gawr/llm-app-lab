"""W8-F2：设置路由新增的两个端点（新建工作区 / 弹原生对话框）。

这两个端点都是 HTTP 契约层的测试，所以 `native_dialog.pick_directory` 在这里
一律被替身接管 —— 真的弹窗口会卡住 CI（没有显示器）也会卡住本地测试。
对话框本身的行为在 `tests/unit/test_native_dialog.py` 里逐平台测。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lab import native_dialog, workspace
from lab.api.main import create_app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    target = tmp_path / "data" / "settings.json"
    monkeypatch.setattr(workspace, "settings_path", lambda: target)
    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "data" / "workspaces")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    return TestClient(create_app())


# ------------------------------------------------------------------ 新建工作区


def test_post_workspace_creates_and_selects(client: TestClient, tmp_path: Path) -> None:
    response = client.post("/admin/settings/workspaces", json={"name": "笔记"})
    assert response.status_code == 201
    body = response.json()
    expected = (tmp_path / "data" / "workspaces" / "笔记").resolve()
    assert body == {"working_directory": str(expected), "state": "ok", "problem": None}
    assert expected.is_dir()


def test_post_workspace_is_idempotent(client: TestClient, tmp_path: Path) -> None:
    """再点一次「新建」不该 409：用户想要的还是"用这个目录"。"""
    first = client.post("/admin/settings/workspaces", json={"name": "demo"})
    second = client.post("/admin/settings/workspaces", json={"name": "demo"})
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["working_directory"] == second.json()["working_directory"]


def test_post_workspace_rejects_path_traversal(client: TestClient) -> None:
    """名字里带 `..` 或分隔符必须 422 —— 否则这个入口能建任意目录。"""
    for bad in ("../escape", "a/b", "a\\b", ".."):
        response = client.post("/admin/settings/workspaces", json={"name": bad})
        assert response.status_code == 422, bad
        assert response.json()["error"]["code"] == "invalid_working_directory"


def test_post_workspace_rejects_empty(client: TestClient) -> None:
    response = client.post("/admin/settings/workspaces", json={"name": ""})
    # pydantic 的 min_length 先拦住，走的是框架自己的 422 格式。
    assert response.status_code == 422


def test_post_workspace_requires_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """配了 API_TOKEN 之后，这个端点必须要求令牌。

    `get_settings` 带 `lru_cache`，只在 `create_app()` 之前 setenv 是不够的：
    缓存里可能还是上一个用例留下的「没配 token」的 Settings —— 那样这个用例会
    拿到 200 而**假绿**。仓库既有做法（`tests/api/test_api_auth.py`）是
    setenv 之后立刻 `cache_clear()`，并在 finally 里清回来。
    """
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(workspace, "workspaces_dir", lambda: tmp_path / "workspaces")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    monkeypatch.setenv("API_TOKEN", "s3cret")
    from lab.core.config import get_settings

    get_settings.cache_clear()
    try:
        client = TestClient(create_app())

        assert client.post("/admin/settings/workspaces", json={"name": "x"}).status_code == 401
        assert (
            client.post(
                "/admin/settings/workspaces",
                json={"name": "x"},
                headers={"x-api-token": "s3cret"},
            ).status_code
            == 201
        )
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


# ------------------------------------------------------------------ 弹原生对话框


def test_pick_returns_null_when_user_cancels(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """取消必须返回 `null` 并且**不改任何设置**。"""
    before = client.get("/admin/settings").json()
    monkeypatch.setattr(native_dialog, "pick_directory", lambda **_: None)

    response = client.post("/admin/settings/working-directory/pick")
    assert response.status_code == 200
    assert response.json() is None
    assert client.get("/admin/settings").json() == before


def test_pick_sets_the_directory(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chosen = tmp_path / "picked"
    chosen.mkdir()
    monkeypatch.setattr(native_dialog, "pick_directory", lambda **_: str(chosen))

    response = client.post("/admin/settings/working-directory/pick")
    assert response.status_code == 200
    body = response.json()
    assert body["working_directory"] == str(chosen.resolve())
    assert body["state"] == "ok"


def test_pick_surfaces_dialog_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """弹不出来必须是可读的错误，不能是空响应让前端以为用户取消了。"""

    def boom(**_: object) -> str | None:
        raise native_dialog.DirectoryPickerUnavailable("这台机器没有图形界面")

    monkeypatch.setattr(native_dialog, "pick_directory", boom)

    response = client.post("/admin/settings/working-directory/pick")
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "directory_picker_unavailable"
    assert "图形界面" in error["message"]


def test_pick_surfaces_busy(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**_: object) -> str | None:
        raise native_dialog.DirectoryPickerBusy("已经有一个窗口开着")

    monkeypatch.setattr(native_dialog, "pick_directory", boom)

    response = client.post("/admin/settings/working-directory/pick")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "directory_picker_busy"


def test_pick_requires_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    monkeypatch.setenv("API_TOKEN", "s3cret")
    from lab.core.config import get_settings

    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        assert client.post("/admin/settings/working-directory/pick").status_code == 401
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_new_endpoints_are_in_the_openapi_document(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/admin/settings/workspaces"]
    assert "post" in paths["/admin/settings/working-directory/pick"]
