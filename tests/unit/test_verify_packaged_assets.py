"""`scripts/verify_packaged_assets.py` 的回归测试。

这个脚本守的是「部署资产漏打进 wheel」——它自己的判据错了就等于没守。
尤其是 compose 的项目名：子串匹配会让 `name: llm-gateway-broken` 通过，
而那正是要拦的情况（改项目名 = 新建一套卷 = 用户的文档看起来消失了）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

import lab.paths

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_packaged_assets.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_packaged_assets", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_packaged_assets"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def vpa() -> ModuleType:
    return _load_script()


# --------------------------------------------------------------------------
# 1) 项目名解析
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("name: llm-gateway\nservices:\n  db:\n", "llm-gateway"),
        ("# 项目名\nname: llm-gateway\n", "llm-gateway"),
        ("name: 'llm-gateway'\n", "llm-gateway"),
        ('name: "llm-gateway"\n', "llm-gateway"),
        ("name:llm-gateway\n", "llm-gateway"),
        ("name:   llm-gateway   \n", "llm-gateway"),
        # 缩进的 name 是服务里的字段，不是项目名
        ("services:\n  db:\n    name: postgres\n", None),
        ("services: {}\n", None),
        ("", None),
    ],
)
def test_compose_project_name_parses_top_level_name(
    vpa: ModuleType, text: str, expected: str | None
) -> None:
    assert vpa._compose_project_name(text) == expected


def test_compose_project_name_rejects_a_renamed_project(vpa: ModuleType) -> None:
    """子串匹配会漏掉这个 —— 它正是要拦的。"""
    assert vpa._compose_project_name("name: llm-gateway-broken\n") == "llm-gateway-broken"


# --------------------------------------------------------------------------
# 2) main() 的判定
# --------------------------------------------------------------------------


def _make_layout(
    tmp_path: Path,
    *,
    compose_text: str | None = "name: llm-gateway\nservices:\n  postgres:\n    image: x\n",
    versions: int = 2,
    with_index: bool = True,
) -> dict[str, Path]:
    deploy = tmp_path / "deploy"
    migrations = deploy / "migrations"
    versions_dir = migrations / "versions"
    versions_dir.mkdir(parents=True)
    (migrations / "env.py").write_text("", encoding="utf-8")
    (migrations / "script.py.mako").write_text("", encoding="utf-8")
    for index in range(versions):
        (versions_dir / f"000{index}_init.py").write_text("", encoding="utf-8")

    compose = deploy / "compose.yaml"
    if compose_text is not None:
        compose.write_text(compose_text, encoding="utf-8")

    assets = deploy / "web_dist"
    assets.mkdir()
    if with_index:
        (assets / "index.html").write_text("<html></html>", encoding="utf-8")

    return {"compose": compose, "migrations": migrations, "assets": assets}


def _patch_layout(
    monkeypatch: pytest.MonkeyPatch, layout: dict[str, Path], *, root: Path | None
) -> None:
    monkeypatch.setattr(lab.paths, "compose_file", lambda: layout["compose"])
    monkeypatch.setattr(lab.paths, "migrations_dir", lambda: layout["migrations"])
    monkeypatch.setattr(lab.paths, "web_assets_dir", lambda: layout["assets"])
    monkeypatch.setattr(lab.paths, "repo_root", lambda: root)


def test_main_passes_when_installed_assets_are_all_there(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path)
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main(["--expect-installed"]) == 0

    out = capsys.readouterr().out
    assert "迁移脚本 2 个" in out
    assert "部署资产齐全" in out


def test_main_fails_when_it_is_actually_a_checkout(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """可编辑安装会捡到仓库里的文件，那种「齐全」不算数。"""
    layout = _make_layout(tmp_path)
    _patch_layout(monkeypatch, layout, root=tmp_path)

    assert vpa.main(["--expect-installed"]) == 1

    assert "repo_root() 应为 None" in capsys.readouterr().out


def test_main_accepts_a_checkout_without_the_flag(
    vpa: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    layout = _make_layout(tmp_path)
    _patch_layout(monkeypatch, layout, root=tmp_path)

    assert vpa.main([]) == 0


def test_main_fails_when_compose_is_missing(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path, compose_text=None)
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main([]) == 1

    assert "compose_file() 不存在" in capsys.readouterr().out


def test_main_fails_when_the_project_name_changed(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path, compose_text="name: llm-gateway-broken\n")
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main([]) == 1

    out = capsys.readouterr().out
    assert "llm-gateway-broken" in out
    # 错误信息要说清后果，不能只说「不匹配」
    assert "新建一套卷" in out


def test_main_fails_when_a_migration_helper_is_missing(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path)
    (layout["migrations"] / "env.py").unlink()
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main([]) == 1

    assert "缺 env.py" in capsys.readouterr().out


def test_main_fails_when_versions_is_empty(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path, versions=0)
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main([]) == 1

    assert "一个迁移脚本都没有" in capsys.readouterr().out


def test_main_fails_when_the_spa_is_missing(
    vpa: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout = _make_layout(tmp_path, with_index=False)
    _patch_layout(monkeypatch, layout, root=None)

    assert vpa.main([]) == 1

    assert "没有 index.html" in capsys.readouterr().out


# --------------------------------------------------------------------------
# 3) 本仓库自己的资产（不 mock，跑真路径）
# --------------------------------------------------------------------------


def test_the_repository_itself_has_all_the_assets() -> None:
    """这条会在 clean clone 里也跑：没有 web/dist 时只跳过前端那一段。"""
    import lab.paths

    assert lab.paths.compose_file().is_file()
    assert (lab.paths.migrations_dir() / "env.py").is_file()

    text = lab.paths.compose_file().read_text(encoding="utf-8")
    module = _load_script()
    assert module._compose_project_name(text) == "llm-gateway"
