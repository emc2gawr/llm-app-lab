"""`lab.rag_settings` 的单元测试：覆盖文件的读写、降级、嵌套键映射与维度不变式。

照 `tests/unit/test_workspace.py` 的铺法：`settings_path` monkeypatch 到 tmp_path，
不碰仓库里真正的 `data/`。重点不在「正常路径能跑」，而在：

1. **坏文件不能抛异常**。它是用户手改的文件，写错一个逗号不该让设置页打不开。
2. **`embedding_model` 要写进「真正干活的字段」**。`EMBEDDING_PROVIDER=local` 时
   被调用的是 `local_embedding_model`，往 `embedding_model` 里写等于没改。
3. **`embedding_dim` 永远不受覆盖影响**。它是 DDL 的一部分，改了只会在很远
   的地方（INSERT）炸，而不是在这里。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import lab.rag_settings as rag_settings
from lab.core.config import Settings
from lab.core.errors import InvalidRagSettings

_BUILD_ARGS: dict[str, Any] = {
    "embedding_provider": "api",
    "embedding_api_key": "sk-embedding",
    "rerank_provider": "api",
    "rerank_api_key": "sk-rerank",
    "database_url": "postgresql+psycopg://lab:lab@127.0.0.1:5432/lab",
}


def _settings(**overrides: Any) -> Settings:
    """构造一份不读 `.env` 的 `Settings`（显式传全部必填项）。"""
    values = {**_BUILD_ARGS, **overrides}
    return Settings.model_validate(values)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把覆盖文件指到 tmp_path，并确保 `LAB_DATA_DIR` 不会把路径改回仓库。"""
    target = tmp_path / "data" / "rag.json"
    monkeypatch.setattr(rag_settings, "settings_path", lambda: target)
    monkeypatch.delenv("LAB_DATA_DIR", raising=False)
    return target


def test_missing_file_means_no_overrides(isolated: Path) -> None:
    overrides, problem = rag_settings.load_with_problem()

    assert problem is None
    assert overrides == rag_settings.RagOverrides.empty()
    assert overrides == rag_settings.RagOverrides()
    assert rag_settings.overridden_fields(overrides) == []


def test_saved_file_is_plain_json_with_version(isolated: Path) -> None:
    """落盘的是人可读的 JSON，带版本号，字段顺序固定（便于 diff）。"""
    rag_settings.set_fields(embedding_model="my-embedding", rerank_candidates=7)

    payload = json.loads(isolated.read_text(encoding="utf-8"))

    assert payload == {
        "version": rag_settings.RAG_SETTINGS_VERSION,
        "embedding_provider": None,
        "embedding_model": "my-embedding",
        "rerank_provider": None,
        "rerank_model": None,
        "rerank_candidates": 7,
        "rerank_enabled": None,
    }
    assert list(payload) == ["version", *rag_settings.FIELD_NAMES]


def test_set_fields_only_touches_the_named_fields(isolated: Path) -> None:
    rag_settings.set_fields(embedding_provider="local", rerank_candidates=5)

    written = rag_settings.set_fields(rerank_model="qwen-rerank")

    assert written.embedding_provider == "local"
    assert written.rerank_candidates == 5
    assert written.rerank_model == "qwen-rerank"


def test_set_fields_with_none_clears_that_override(isolated: Path) -> None:
    rag_settings.set_fields(embedding_provider="local", rerank_candidates=5)

    written = rag_settings.set_fields(embedding_provider=None)

    assert written.embedding_provider is None
    assert written.rerank_candidates == 5
    assert rag_settings.overridden_fields(written) == ["rerank_candidates"]


def test_set_fields_rejects_unknown_names(isolated: Path) -> None:
    with pytest.raises(TypeError, match="不认识的字段"):
        rag_settings.set_fields(embedding_dim=768)


def test_clear_removes_the_file(isolated: Path) -> None:
    rag_settings.set_fields(embedding_provider="local")
    assert isolated.exists()

    cleared = rag_settings.clear()

    assert cleared == rag_settings.RagOverrides.empty()
    assert isolated.exists() is False


def test_clear_on_a_missing_file_is_not_an_error(isolated: Path) -> None:
    assert rag_settings.clear() == rag_settings.RagOverrides.empty()


# --- 坏文件降级：一条都不许抛 -------------------------------------------------


def _write_raw(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_invalid_json_degrades_without_raising(isolated: Path) -> None:
    _write_raw(isolated, '{"embedding_provider": "local",}')

    overrides, problem = rag_settings.load_with_problem()

    assert overrides == rag_settings.RagOverrides.empty()
    assert problem is not None and "不是合法 JSON" in problem


def test_non_object_top_level_degrades(isolated: Path) -> None:
    _write_raw(isolated, json.dumps(["not", "an", "object"]))

    overrides, problem = rag_settings.load_with_problem()

    assert overrides == rag_settings.RagOverrides.empty()
    assert problem is not None and "顶层应该是对象" in problem


def test_wrong_field_type_degrades(isolated: Path) -> None:
    _write_raw(isolated, json.dumps({"rerank_candidates": "二十"}))

    overrides, problem = rag_settings.load_with_problem()

    assert overrides == rag_settings.RagOverrides.empty()
    assert problem is not None and "rerank_candidates 不是整数" in problem


def test_bool_is_not_accepted_as_an_int(isolated: Path) -> None:
    """`true` 不能被当成 1（bool 是 int 的子类，这条容易漏）。"""
    _write_raw(isolated, json.dumps({"rerank_candidates": True}))

    _, problem = rag_settings.load_with_problem()

    assert problem is not None and "不是整数" in problem


def test_unreadable_file_degrades(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_raw(isolated, "{}")

    def boom(self: Path, *args: Any, **kwargs: Any) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", boom)

    overrides, problem = rag_settings.load_with_problem()

    assert overrides == rag_settings.RagOverrides.empty()
    assert problem is not None and "读不了" in problem


def test_load_logs_a_warning_when_the_file_is_broken(
    isolated: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_raw(isolated, "not json at all")

    with caplog.at_level("WARNING", logger="lab.rag_settings"):
        rag_settings.load()

    assert "向量与精排覆盖文件有问题" in caplog.text


def test_null_fields_read_back_as_none(isolated: Path) -> None:
    """显式 null 与缺键等价：都是「没有覆盖」。"""
    _write_raw(isolated, json.dumps({"embedding_example": None, "rerank_enabled": None}))

    overrides, problem = rag_settings.load_with_problem()

    assert problem is None
    assert overrides == rag_settings.RagOverrides.empty()


def test_extra_keys_are_ignored(isolated: Path) -> None:
    """手写在文件里的其它键（包括 `embedding_dim`）不报错也不生效。"""
    _write_raw(
        isolated,
        json.dumps({"embedding_model": "m", "embedding_dim": 768, "some_future_key": 1}),
    )

    overrides, problem = rag_settings.load_with_problem()

    assert problem is None
    assert overrides.embedding_model == "m"


# --- 写入前校验 ---------------------------------------------------------------


def test_save_rejects_an_unknown_embedding_provider(isolated: Path) -> None:
    with pytest.raises(InvalidRagSettings, match="embedding_provider 只能是"):
        rag_settings.save(rag_settings.RagOverrides(embedding_provider="dashscope"))

    assert isolated.exists() is False


def test_save_rejects_an_unknown_rerank_provider(isolated: Path) -> None:
    with pytest.raises(InvalidRagSettings, match="rerank_provider 只能是"):
        rag_settings.save(rag_settings.RagOverrides(rerank_provider="cohere"))


def test_save_rejects_an_empty_model_name(isolated: Path) -> None:
    with pytest.raises(InvalidRagSettings, match="不能是空串"):
        rag_settings.save(rag_settings.RagOverrides(embedding_model="   "))


@pytest.mark.parametrize("candidates", [0, 101, -3])
def test_save_rejects_out_of_range_candidates(isolated: Path, candidates: int) -> None:
    with pytest.raises(InvalidRagSettings, match="rerank_candidates 必须在"):
        rag_settings.save(rag_settings.RagOverrides(rerank_candidates=candidates))


def test_write_is_atomic_and_leaves_no_tmp_file(isolated: Path) -> None:
    rag_settings.set_fields(embedding_provider="local")

    leftovers = list(isolated.parent.glob("*.tmp"))

    assert leftovers == []


# --- effective_settings：把覆盖叠到 Settings 上 -------------------------------


def test_effective_settings_without_overrides_returns_the_input(isolated: Path) -> None:
    base = _settings()

    assert rag_settings.effective_settings(base) is base


def test_effective_settings_overrides_the_provider(isolated: Path) -> None:
    base = _settings()
    rag_settings.set_fields(embedding_provider="local")

    effective = rag_settings.effective_settings(base)

    assert effective.embedding_provider == "local"
    assert base.embedding_provider == "api", "不能改动入参"


def test_local_provider_model_goes_to_local_embedding_model(isolated: Path) -> None:
    """`EMBEDDING_PROVIDER=local` 时真正干活的是 `local_embedding_model`。"""
    rag_settings.set_fields(embedding_provider="local", embedding_model="my-local-model")

    effective = rag_settings.effective_settings(_settings())

    assert effective.local_embedding_model == "my-local-model"
    assert effective.embedding_model == _settings().embedding_model


def test_api_provider_model_goes_to_embedding_model(isolated: Path) -> None:
    rag_settings.set_fields(embedding_model="my-api-model")

    effective = rag_settings.effective_settings(_settings(embedding_provider="api"))

    assert effective.embedding_model == "my-api-model"


def test_model_override_follows_the_provider_override_in_the_same_save(
    isolated: Path,
) -> None:
    """provider 与 model 一起改写时，要按**改写后**的 provider 决定键。"""
    rag_settings.set_fields(embedding_provider="local", embedding_model="both-at-once")

    effective = rag_settings.effective_settings(_settings(embedding_provider="api"))

    assert effective.embedding_provider == "local"
    assert effective.local_embedding_model == "both-at-once"
    assert effective.embedding_model == _settings().embedding_model


def test_rerank_model_goes_to_local_rerank_model_for_local(isolated: Path) -> None:
    rag_settings.set_fields(rerank_provider="local", rerank_model="my-local-reranker")

    effective = rag_settings.effective_settings(_settings(rerank_provider="api"))

    assert effective.rerank_provider == "local"
    assert effective.local_rerank_model == "my-local-reranker"


def test_rerank_model_goes_to_rerank_model_for_api(isolated: Path) -> None:
    rag_settings.set_fields(rerank_model="my-api-reranker")

    effective = rag_settings.effective_settings(_settings(rerank_provider="api"))

    assert effective.rerank_model == "my-api-reranker"


def test_effective_settings_carries_the_remaining_flags(isolated: Path) -> None:
    rag_settings.set_fields(rerank_candidates=7, rerank_enabled=False)

    effective = rag_settings.effective_settings(_settings())

    assert effective.rerank_candidates == 7
    assert effective.rerank_enabled is False


def test_effective_settings_never_touches_the_embedding_dim(isolated: Path) -> None:
    """维度是 DDL 的一部分：文件里写了、也当没写。"""
    _write_raw(isolated, json.dumps({"embedding_dim": 768, "dim": 256}))

    effective = rag_settings.effective_settings(_settings())

    assert effective.embedding_dim == 1024


def test_effective_settings_ignores_an_unknown_provider_from_the_file(
    isolated: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """手写进去的非法枚举值：忽略这条，其余覆盖照常生效，不抛给 pydantic。"""
    _write_raw(
        isolated,
        json.dumps({"embedding_provider": "dashscope", "rerank_candidates": 9}),
    )

    with caplog.at_level("WARNING", logger="lab.rag_settings"):
        effective = rag_settings.effective_settings(_settings())

    assert effective.embedding_provider == "api"
    assert effective.rerank_candidates == 9
    assert "不认识" in caplog.text


def test_effective_settings_clamps_candidates_written_behind_our_back(
    isolated: Path,
) -> None:
    """手写成 500：读的时候 clamp 到 100，不让 `Settings` 的下游炸。"""
    _write_raw(isolated, json.dumps({"rerank_candidates": 500}))

    effective = rag_settings.effective_settings(_settings())

    assert effective.rerank_candidates == rag_settings.MAX_RERANK_CANDIDATES


def test_effective_settings_ignores_a_broken_file(isolated: Path) -> None:
    _write_raw(isolated, "{oops")
    base = _settings()

    assert rag_settings.effective_settings(base) is base


def test_effective_settings_defaults_to_the_process_settings(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不传参时取 `get_settings()` —— 不是重新 `Settings()`（`.env` 只读一次）。"""
    base = _settings(timeout_s=7.5)
    monkeypatch.setattr(rag_settings, "get_settings", lambda: base)
    rag_settings.set_fields(rerank_enabled=False)

    effective = rag_settings.effective_settings()

    assert effective.rerank_enabled is False
    # 7.5 只可能从 base 抄来，证明基座是 `get_settings()` 而不是新造的 `Settings()`。
    assert effective.timeout_s == pytest.approx(7.5)


def test_overridden_fields_keeps_the_declared_order(isolated: Path) -> None:
    rag_settings.set_fields(
        rerank_enabled=True,
        embedding_model="m",
        rerank_candidates=3,
    )

    overrides = rag_settings.load()

    assert rag_settings.overridden_fields(overrides) == [
        "embedding_model",
        "rerank_candidates",
        "rerank_enabled",
    ]
