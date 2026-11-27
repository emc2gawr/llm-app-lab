"""`scripts/verify_release_zip.py` 的回归测试。

这个脚本守的是「release zip 打出来了但装不上」——它自己的判据错了就等于没守。
四类失误都不会让打包过程报错，所以只有事后验能抓住；那么「验得对不对」
本身就必须有测试。

W9 的真实事故形状是第 4 类之外的一种：**zip 内容比当前源码旧**。
那个包在自己的时代是合法的（顶层目录对、wheel 在、权限位对），
所以它靠 `--expect-version` 与目录名比对才能被抓到。
"""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_release_zip.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_release_zip", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_release_zip"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def vrz() -> ModuleType:
    return _load_script()


def _make_zip(
    path: Path,
    *,
    root: str = "llm-app-lab-0.4.0",
    wheel: str = "lab-0.4.0-py3-none-any.whl",
    sh_mode: int = 0o755,
    include: tuple[str, ...] = ("start.sh", "start.ps1", "README.md"),
    extra: tuple[str, ...] = (),
) -> Path:
    """按参数造一个 zip。每个参数对应一类故意做坏的地方。"""
    entries: list[tuple[str, int]] = [(f"{root}/{wheel}", 0o644)]
    for name in include:
        mode = sh_mode if name == "start.sh" else 0o644
        entries.append((f"{root}/{name}", mode))
    for name in extra:
        entries.append((name, 0o644))

    with zipfile.ZipFile(path, "w") as zf:
        for name, mode in entries:
            info = zipfile.ZipInfo(name)
            # 高 16 位是 st_mode。不设的话 external_attr 默认不带权限位，
            # 于是「权限位缺失」这条会永远报错 —— 那不是测试要的行为。
            info.external_attr = mode << 16
            zf.writestr(info, b"x")
    return path


# --------------------------------------------------------------------------
# 1) 正例：全都对时必须过（否则这道校验会变成永久红灯）
# --------------------------------------------------------------------------


def test_a_good_zip_passes(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    zip_path = _make_zip(tmp_path / "good.zip")

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 0
    assert "校验通过" in capsys.readouterr().out


# --------------------------------------------------------------------------
# 2) 四类失误，每类都必须被抓到
# --------------------------------------------------------------------------


def test_start_sh_without_exec_bit_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """W8 真踩过：`./start.sh` 是 Permission denied，但 `bash start.sh` 又能跑。"""
    zip_path = _make_zip(tmp_path / "noexec.zip", sh_mode=0o644)

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1

    out = capsys.readouterr().out
    assert "没有可执行位" in out
    # 错误信息要说清后果，不能只说「不匹配」
    assert "Permission denied" in out


def test_two_top_level_dirs_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """解压出来是散文件，`cd llm-app-lab-<version>` 那个所有人都照抄的路径不存在。"""
    zip_path = _make_zip(tmp_path / "twotop.zip", extra=("stray/note.txt",))

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert "顶层目录不唯一" in capsys.readouterr().out


def test_missing_wheel_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    zip_path = _make_zip(tmp_path / "nowheel.zip", wheel="not-a-wheel.txt")

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert "wheel 数量应为 1" in capsys.readouterr().out


def test_two_wheels_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`uv pip install dist/*.whl` 通配到两个会直接报错。"""
    zip_path = _make_zip(tmp_path / "twowheels.zip")
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr("llm-app-lab-0.4.0/lab-0.4.0-old.whl", b"x")

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert "wheel 数量应为 1" in capsys.readouterr().out


@pytest.mark.parametrize("missing", ["start.sh", "start.ps1", "README.md"])
def test_each_missing_required_file_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    keep = tuple(n for n in ("start.sh", "start.ps1", "README.md") if n != missing)
    zip_path = _make_zip(tmp_path / f"no_{missing}.zip", include=keep)

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert f"缺少 {missing}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        # 浅层 `../x`：`..` 自己成了一个顶层目录，先被「顶层目录不唯一」拦下
        ("../escaped.txt", "顶层目录不唯一"),
        # 嵌套 `a/../../x`：顶层目录正常，只能靠 `..` 检查
        ("llm-app-lab-0.4.0/../../escaped.txt", "条目里有 .."),
    ],
)
def test_zip_slip_is_caught(
    vrz: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    entry: str,
    reason: str,
) -> None:
    """条目跑到顶层目录之外 —— 解压会往上层写文件。

    两种形状都必须被拦。拦住的原因可以不同（浅层那种先撞上顶层目录检查），
    但都不能通过 —— 这里断的是「被拦住了且说出了原因」，不是某一条分支。
    """
    zip_path = _make_zip(tmp_path / "slip.zip", extra=(entry,))

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert reason in capsys.readouterr().out


# --------------------------------------------------------------------------
# 3) 版本漂移 —— W9 那个坏包的真实形状
# --------------------------------------------------------------------------


def test_a_stale_version_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """W9 坏包的形状：包本身在那个时代完全合法，只是比源码旧。

    顶层目录、wheel、权限位全对，所以只有「目录名版本 vs 期望版本」
    这一条能抓住它。改成 0.4.0 之后忘了重建包，就是这个样子。
    """
    zip_path = _make_zip(
        tmp_path / "stale.zip", root="llm-app-lab-0.3.0", wheel="lab-0.3.0-py3-none-any.whl"
    )

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1

    out = capsys.readouterr().out
    assert "0.3.0 != 期望 0.4.0" in out
    assert "忘了重建包" in out


def test_wheel_version_disagreeing_with_the_dir_is_caught(
    vrz: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """目录名与 wheel 名都错但错得一样时，靠 expected_version 兜；
    只有一个错时，靠两者互相比。这里测后者。"""
    zip_path = _make_zip(tmp_path / "mismatch.zip", wheel="lab-0.3.0-py3-none-any.whl")

    assert vrz.main([str(zip_path), "--expect-version", "0.4.0"]) == 1
    assert "与目录名不一致" in capsys.readouterr().out


# --------------------------------------------------------------------------
# 4) 自动找 zip：dist/ 里有两个时必须拒绝，而不是随便挑一个
# --------------------------------------------------------------------------


def test_picking_the_zip_refuses_an_ambiguous_dist_dir(
    vrz: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`dist/` 里躺着两版 zip 时，CI 若「找到一个就验」，验的可能是上一版 ——
    那正是这道校验要防的假绿。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    _make_zip(
        dist / "llm-app-lab-0.3.0.zip", root="llm-app-lab-0.3.0", wheel="lab-0.3.0-py3-none-any.whl"
    )
    _make_zip(dist / "llm-app-lab-0.4.0.zip")
    monkeypatch.setattr(vrz, "_REPO_ROOT", tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        vrz._pick_zip(None)
    assert "恰好有 1 个 zip" in str(excinfo.value)


def test_picking_the_zip_accepts_a_single_candidate(
    vrz: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    expected = _make_zip(dist / "llm-app-lab-0.4.0.zip")
    monkeypatch.setattr(vrz, "_REPO_ROOT", tmp_path)

    assert vrz._pick_zip(None) == expected


# --------------------------------------------------------------------------
# 5) 本仓库自己的版本号与构建脚本没漂移（真文件，不 mock）
# --------------------------------------------------------------------------


def test_build_release_delegates_to_this_script() -> None:
    """两份实现必然漂移 —— 这道校验存在的全部意义就是「它不跟着构建脚本烂掉」。

    所以断言真源只有一处：build_release.sh 里必须调用本脚本，而不能再内联一遍。
    """
    repo_root = _SCRIPT.parents[1]
    script = (repo_root / "scripts" / "build_release.sh").read_text(encoding="utf-8")

    assert "verify_release_zip.py" in script
    # 不能靠「有没有 import zipfile」判断：build_release.sh 生成 zip 时
    # 本来就要 import 它。真正的特征是那些**校验专有**的报错串 ——
    # 它们只会出现在验证逻辑里，打包逻辑不需要它们。
    # 用函数名而不是报错原文：报错原文会被注释引用（本脚本的注释里就写了
    # 「忘了重建包」来解释这条校验为什么存在），拿它当特征会误报。
    for verifier_only in ("_pick_zip", "_project_version", "def verify("):
        assert verifier_only not in script, f"校验逻辑还内联在 build_release.sh 里：{verifier_only}"


def test_ci_runs_it_too() -> None:
    """CI 里没人跑 = 攒下来的欠账（W9 §9.1 第 2 条）。"""
    repo_root = _SCRIPT.parents[1]
    ci = (repo_root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "verify_release_zip.py" in ci
    assert "build_release.sh" in ci


def test_expected_version_defaults_to_pyproject() -> None:
    """不给 --expect-version 时从 pyproject.toml 读，不猜。"""
    module = _load_script()
    repo_root = _SCRIPT.parents[1]
    import tomllib

    with (repo_root / "pyproject.toml").open("rb") as f:
        expected = tomllib.load(f)["project"]["version"]

    assert module._project_version() == expected
