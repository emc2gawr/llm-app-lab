"""W8-B2：设置接口 + 三个文件工具真的出现在注册表里。

两个文件合起来守一件事：**设置页改了目录，模型下一步就能用上**。分成
`test_api_settings.py`（HTTP 契约）与 `test_file_tool_wiring.py`（注册表接线）
是因为它们的失败方式不同：前者是「界面报错」，后者是「界面说保存成功，
但模型还是说没有权限」—— 那种只有看注册表才能发现。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lab import workspace
from lab.api.main import create_app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    """一个把设置文件指到 tmp_path 的应用。"""
    target = tmp_path / "data" / "settings.json"
    monkeypatch.setattr(workspace, "settings_path", lambda: target)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    return TestClient(create_app())


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    target = tmp_path / "workdir"
    target.mkdir()
    (target / "hello.txt").write_text("hi", encoding="utf-8")
    return target


# ------------------------------------------------------------------ GET


def test_get_settings_reports_unset(client: TestClient) -> None:
    response = client.get("/admin/settings")
    assert response.status_code == 200
    body = response.json()
    assert body == {"working_directory": None, "state": "unset", "problem": None}


def test_get_settings_after_put(client: TestClient, workdir: Path) -> None:
    client.put("/admin/settings/working-directory", json={"path": str(workdir)})
    body = client.get("/admin/settings").json()
    assert body["working_directory"] == str(workdir.resolve())
    assert body["state"] == "ok"


def test_get_settings_reports_a_vanished_directory(client: TestClient, workdir: Path) -> None:
    """配过之后目录被删：`state` 必须是 `missing`，前端据此提示重新选择。"""
    client.put("/admin/settings/working-directory", json={"path": str(workdir)})
    shutil.rmtree(workdir)
    body = client.get("/admin/settings").json()
    assert body["state"] == "missing"
    assert body["working_directory"] == str(workdir.resolve())


def test_get_settings_surfaces_a_broken_file(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """设置文件被手改坏了：`problem` 要说清是什么坏了，不能让用户对着「未设置」发愣。"""
    broken = tmp_path / "data" / "settings.json"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{oops", encoding="utf-8")

    body = client.get("/admin/settings").json()
    assert body["state"] == "unset"
    assert body["problem"] is not None
    assert "不是合法 JSON" in body["problem"]


# ------------------------------------------------------------------ PUT


def test_put_sets_the_directory(client: TestClient, workdir: Path) -> None:
    response = client.put("/admin/settings/working-directory", json={"path": str(workdir)})
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "ok"
    assert body["working_directory"] == str(workdir.resolve())
    assert body["problem"] is None


def test_put_relative_path_is_422(client: TestClient) -> None:
    response = client.put("/admin/settings/working-directory", json={"path": "relative/dir"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_working_directory"


def test_put_missing_directory_is_404(client: TestClient, tmp_path: Path) -> None:
    response = client.put(
        "/admin/settings/working-directory", json={"path": str(tmp_path / "nope")}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "working_directory_not_found"


def test_put_a_file_is_422(client: TestClient, workdir: Path) -> None:
    response = client.put(
        "/admin/settings/working-directory", json={"path": str(workdir / "hello.txt")}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_working_directory"


def test_put_empty_string_is_422_by_pydantic(client: TestClient) -> None:
    """空串在 pydantic 那层就被拦下（`min_length=1`），走的是标准 422 校验错误。"""
    response = client.put("/admin/settings/working-directory", json={"path": ""})
    assert response.status_code == 422


def test_put_without_path_is_422(client: TestClient) -> None:
    assert client.put("/admin/settings/working-directory", json={}).status_code == 422


def test_put_is_idempotent(client: TestClient, workdir: Path) -> None:
    first = client.put("/admin/settings/working-directory", json={"path": str(workdir)}).json()
    second = client.put("/admin/settings/working-directory", json={"path": str(workdir)}).json()
    assert first == second


# ------------------------------------------------------------------ DELETE


def test_delete_clears_the_directory(client: TestClient, workdir: Path) -> None:
    client.put("/admin/settings/working-directory", json={"path": str(workdir)})
    response = client.delete("/admin/settings/working-directory")
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "unset"
    assert body["working_directory"] is None
    assert client.get("/admin/settings").json()["state"] == "unset"


def test_delete_when_never_set_is_fine(client: TestClient) -> None:
    assert client.delete("/admin/settings/working-directory").status_code == 200


# ------------------------------------------------------------------ 鉴权与文档


def test_settings_require_a_token_when_one_is_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """配了 `API_TOKEN` 之后，没带头的请求必须 401 —— 三个端点都不能漏。"""
    monkeypatch.setattr(workspace, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    monkeypatch.setenv("API_TOKEN", "s3cret")
    from lab.core.config import get_settings

    get_settings.cache_clear()
    try:
        guarded = TestClient(create_app())
        assert guarded.get("/admin/settings").status_code == 401
        assert (
            guarded.put("/admin/settings/working-directory", json={"path": "/"}).status_code == 401
        )
        assert guarded.delete("/admin/settings/working-directory").status_code == 401

        headers = {"X-API-Token": "s3cret"}
        assert guarded.get("/admin/settings", headers=headers).status_code == 200
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_settings_endpoints_are_in_the_openapi_document(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "/admin/settings" in paths
    assert "/admin/settings/working-directory" in paths
    assert set(paths["/admin/settings/working-directory"]) == {"put", "delete"}


def test_saving_the_directory_leaves_the_repo_data_dir_alone(
    client: TestClient, workdir: Path
) -> None:
    """保存的是 tmp_path 里的设置文件，不许碰仓库 `data/`。

    这条守的是一个很容易犯的错：`settings_path()` 忘了走 `app_data_dir()`，
    测试就会往仓库里写文件，而且每次跑都写 —— 直到某天有人发现 `data/` 变了。
    """
    before = os.path.exists("data/settings.json")
    client.put("/admin/settings/working-directory", json={"path": str(workdir)})
    assert os.path.exists("data/settings.json") is before
