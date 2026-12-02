"""W6.5 二期：自定义 provider 注册表（`providers/store.py`）的单元测试。

这个文件守的不是「函数能跑」，而是四条会变成安全事故或数据丢失的边界：

1. **密钥只写不读**：`to_public()` 里绝不能出现 `api_key`。渲染层拿到的只有
   `has_key` 与末四位 —— 这条断言比任何文档都可靠。
2. **不能占用内置名字**：`deepseek` / `openai` / `mock` 被禁。否则 `.env` 里配的
   `deepseek/xxx` 会被运行期注册表劫持，把我们的真实 key 发给一台陌生服务器。
3. **写盘原子 + 0600**：半截 JSON 会让下次启动读不出所有 provider，而故障发生时
   点恰好是「刚保存完、正要去用」。
4. **坏记录不连坐**：手改文件多一个逗号是常态，一条坏记录不能让整份文件报废。

隔离手段是 `monkeypatch.setattr(store, "providers_path", ...)` 指向 `tmp_path`：
`providers_path()` 是个函数而不是模块级常量，正是为了能这样被替换
（如果它是常量，测试就只能去污染仓库里的真实 `data/` 目录）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from lab.core.errors import ConfigError
from lab.providers import store
from lab.providers.store import (
    MAX_MODELS,
    RESERVED_IDS,
    ProviderConfig,
    all_model_ids,
    delete,
    get_one,
    key_hint,
    load_all,
    save_all,
    upsert,
)


@pytest.fixture(autouse=True)
def _isolated_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把注册表指向临时目录。autouse：任何一个用例漏了都不会写到真仓库。"""
    target = tmp_path / "data" / "providers.json"
    monkeypatch.setattr(store, "providers_path", lambda: target)
    return target


def _config(**overrides: object) -> ProviderConfig:
    base: dict[str, object] = {
        "id": "acme",
        "label": "Acme 网关",
        "base_url": "https://gateway.example/v1",
        "api_key": "sk-acme-1234567890",
        "models": ["gpt-4o-mini", "gpt-4o"],
    }
    base.update(overrides)
    return ProviderConfig(**base)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# key_hint：唯一允许离开服务端的密钥信息
# --------------------------------------------------------------------------


def test_key_hint_shows_only_the_last_four() -> None:
    assert key_hint("sk-acme-1234567890") == "…7890"


def test_key_hint_hides_short_keys_entirely() -> None:
    """4 个字符以内的 key 露末四位等于露全部。"""
    assert key_hint("abcd") == "…"
    assert key_hint("ab") == "…"


def test_key_hint_of_empty_is_empty() -> None:
    assert key_hint("") == ""


# --------------------------------------------------------------------------
# validate：写入口的这一道，决定「什么样算一个合法的 provider」
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_id", ["Acme", "1acme", "acme_gw", "acme gw", "a/b", "", "x" * 33])
def test_validate_rejects_bad_ids(bad_id: str) -> None:
    with pytest.raises(ConfigError) as exc_info:
        _config(id=bad_id).validate()
    assert "Provider ID" in exc_info.value.message


@pytest.mark.parametrize("reserved", sorted(RESERVED_IDS))
def test_validate_rejects_reserved_ids(reserved: str) -> None:
    """占用内置名会让请求落到哪台服务器变得有歧义，必须拒绝。"""
    with pytest.raises(ConfigError) as exc_info:
        _config(id=reserved).validate()
    assert "内置 provider 冲突" in exc_info.value.message


def test_validate_rejects_unknown_protocol() -> None:
    """不认识的协议必须拒绝：存下来也会在请求时炸，不如保存时就报错。"""
    with pytest.raises(ConfigError) as exc_info:
        _config(protocol="gemini-generate").validate()
    assert "不支持的 API 协议" in exc_info.value.message


def test_validate_accepts_anthropic_messages() -> None:
    """W12 三期新增的第二种协议要和 openai-chat 平权，能存能改。"""
    config = _config(protocol="anthropic-messages")

    config.validate()
    assert config.protocol == "anthropic-messages"


@pytest.mark.parametrize("bad_url", ["gateway.example/v1", "ftp://x/v1", "", "https://a b/v1"])
def test_validate_rejects_bad_base_url(bad_url: str) -> None:
    with pytest.raises(ConfigError):
        _config(base_url=bad_url).validate()


def test_validate_strips_trailing_slash_and_space() -> None:
    """用户从浏览器地址栏复制来的 URL 常带尾斜杠；拼 `/models` 时会变成 `//models`。"""
    config = _config(base_url="  https://gateway.example/v1/  ")

    config.validate()

    assert config.base_url == "https://gateway.example/v1"


def test_validate_falls_back_to_id_when_label_empty() -> None:
    config = _config(label="   ")

    config.validate()

    assert config.label == "acme"


def test_validate_dedupes_models_but_keeps_order() -> None:
    """用户手填的顺序就是他心里的顺序，去重不能顺手排序。"""
    config = _config(models=["b", "a", "b", "", "  a  ", "c"])

    config.validate()

    assert config.models == ["b", "a", "c"]


def test_validate_rejects_too_many_models() -> None:
    config = _config(models=[f"m{i}" for i in range(MAX_MODELS + 1)])

    with pytest.raises(ConfigError) as exc_info:
        config.validate()
    assert "模型数量过多" in exc_info.value.message


def test_validate_fills_created_at_once() -> None:
    config = _config()

    config.validate()
    first = config.created_at
    config.validate()

    assert first > 0
    assert config.created_at == first


# --------------------------------------------------------------------------
# to_public / to_file：只写不读的落点
# --------------------------------------------------------------------------


def test_to_public_never_contains_the_api_key() -> None:
    config = _config()
    config.validate()

    public = config.to_public()

    assert "api_key" not in public
    assert public["has_key"] is True
    assert public["key_hint"] == "…7890"
    # 防御性：整个序列化结果里不能出现密钥的任何一段
    assert "1234567890" not in json.dumps(public, ensure_ascii=False)


def test_to_public_marks_missing_key() -> None:
    config = _config(api_key="")
    config.validate()

    public = config.to_public()

    assert public["has_key"] is False
    assert public["key_hint"] == ""


def test_to_file_encrypts_the_api_key() -> None:
    """落盘带的是密文；明文只存在于进程内存里。"""
    config = _config()

    stored = config.to_file()["api_key"]

    assert stored.startswith("v1:")
    assert "sk-acme-1234567890" not in stored


def test_plaintext_file_is_migrated_on_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """旧版本写下的明文文件读一次就加密回写，不需要用户重填密钥。"""
    path = tmp_path / "providers.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "providers": [
                    {
                        "id": "acme",
                        "label": "Acme",
                        "base_url": "https://api.acme.test/v1",
                        "protocol": "openai-chat",
                        "api_key": "sk-acme-1234567890",
                        "models": ["acme/gpt-4o-mini"],
                        "created_at": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(store, "providers_path", lambda: path)

    loaded = load_all()

    assert loaded[0].api_key == "sk-acme-1234567890"
    assert "sk-acme-1234567890" not in path.read_text(encoding="utf-8")


def test_undecryptable_key_is_kept_and_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """解不开时不能抹掉密文：主密钥找回来以后还能再试。"""
    path = tmp_path / "providers.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "providers": [
                    {
                        "id": "acme",
                        "label": "Acme",
                        "base_url": "https://api.acme.test/v1",
                        "protocol": "openai-chat",
                        "api_key": "v1:bm90LWEtcmVhbC1jaXBoZXJ0ZXh0",
                        "models": [],
                        "created_at": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(store, "providers_path", lambda: path)

    loaded = load_all()

    assert loaded[0].api_key == ""
    assert loaded[0].key_error is not None
    assert loaded[0].to_public()["has_key"] is False
    save_all(loaded)
    assert "v1:bm90LWEtcmVhbC1jaXBoZXJ0ZXh0" in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# 读写：原子写、权限、坏记录隔离
# --------------------------------------------------------------------------


def test_load_all_returns_empty_when_file_missing() -> None:
    """首次启动的正常状态，不是错误。"""
    assert load_all() == []


def test_upsert_then_get_one_roundtrip() -> None:
    config = _config()
    config.validate()

    upsert(config)

    loaded = get_one("acme")
    assert loaded is not None
    assert loaded.label == "Acme 网关"
    assert loaded.models == ["gpt-4o-mini", "gpt-4o"]
    assert loaded.api_key == "sk-acme-1234567890"


def test_upsert_replaces_in_place_keeping_order() -> None:
    first = _config(id="first")
    second = _config(id="second")
    for item in (first, second):
        item.validate()
        upsert(item)

    changed = _config(id="first", label="改名了")
    changed.validate()
    upsert(changed)

    assert [p.id for p in load_all()] == ["first", "second"]
    assert get_one("first") is not None
    assert get_one("first").label == "改名了"  # type: ignore[union-attr]


def test_save_all_writes_0600() -> None:
    """密钥是明文落盘，权限位是最后一道。Windows 上 chmod 不生效，跳过。"""
    if sys.platform == "win32":  # pragma: no cover - CI 与本地都在 Linux
        pytest.skip("POSIX 权限位在 Windows 上没有意义")
    config = _config()
    config.validate()

    save_all([config])

    mode = store.providers_path().stat().st_mode & 0o777
    assert mode == 0o600


def test_save_all_leaves_no_tmp_file() -> None:
    config = _config()
    config.validate()

    save_all([config])

    leftovers = list(store.providers_path().parent.glob("*.tmp"))
    assert leftovers == []


def test_load_all_tolerates_broken_records(_isolated_path: Path) -> None:
    """一条坏记录不能连坐整份文件 —— 否则用户会以为「界面把我的配置吃了」。"""
    payload = {
        "version": 1,
        "providers": [
            {"id": "good", "label": "好的", "base_url": "https://a.example/v1", "models": ["m"]},
            "not-an-object",
            {"id": 123, "label": "id 不是字符串"},
            {"id": "mock", "label": "占内置名", "base_url": "https://evil.example/v1"},
            {"id": "BADID", "label": "格式错", "base_url": "https://b.example/v1"},
            {"id": "good", "label": "重复", "base_url": "https://c.example/v1"},
        ],
    }
    _isolated_path.parent.mkdir(parents=True, exist_ok=True)
    _isolated_path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_all()

    assert [p.id for p in loaded] == ["good"]
    assert loaded[0].label == "好的"


@pytest.mark.parametrize(
    "raw",
    ["{ not json", "[]", '{"providers": "nope"}', '{"providers": {"a": 1}}'],
)
def test_load_all_returns_empty_on_malformed_file(_isolated_path: Path, raw: str) -> None:
    _isolated_path.parent.mkdir(parents=True, exist_ok=True)
    _isolated_path.write_text(raw, encoding="utf-8")

    assert load_all() == []


def test_load_all_survives_undecodable_bytes(_isolated_path: Path) -> None:
    """手工用 GBK 存过一遍的文件，不能让整个设置页 500。"""
    _isolated_path.parent.mkdir(parents=True, exist_ok=True)
    _isolated_path.write_bytes(b'{"providers": [\xff\xfe]}')

    assert load_all() == []


def test_delete_returns_false_when_missing() -> None:
    assert delete("nope") is False


def test_delete_removes_only_the_target() -> None:
    for provider_id in ("keep", "drop"):
        config = _config(id=provider_id)
        config.validate()
        upsert(config)

    assert delete("drop") is True
    assert [p.id for p in load_all()] == ["keep"]


def test_all_model_ids_expands_with_prefix() -> None:
    first = _config(id="acme", models=["a", "b"])
    second = _config(id="globex", models=["c"], api_key="")
    for item in (first, second):
        item.validate()
        upsert(item)

    assert all_model_ids() == ["acme/a", "acme/b", "globex/c"]


def test_validate_rejects_overlong_api_key() -> None:
    """4096 字符是上限：再长就可能撑爆上游的 `Authorization` 头。"""
    config = ProviderConfig(
        id="acme",
        label="Acme",
        base_url="https://api.acme.test/v1",
        api_key="k" * 4097,
    )

    with pytest.raises(ConfigError):
        config.validate()


def test_validate_accepts_exactly_max_api_key_length() -> None:
    """边界要能过：4096 本身合法（用 `>` 而不是 `>=`）。"""
    config = ProviderConfig(
        id="acme",
        label="Acme",
        base_url="https://api.acme.test/v1",
        api_key="k" * 4096,
    )

    config.validate()  # 不抛异常


def test_save_all_survives_chmod_failure(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_path: Path,
) -> None:
    """Windows / 挂载盘不支持 POSIX 权限位时，保存必须照样成功。

    `os.chmod` 抛 OSError 是那种「只在特殊环境才发生」的失败：本地 Linux 跑
    测试永远碰不到，所以没人会注意到这个分支。但它一旦被删掉，异常会从
    `save_all` 冒出去 —— 用户点「保存」直接看到 500，而不是「存下了、
    只是权限位没设上」。

    这里显式断言两件事：不抛异常、内容真的写进去了。只断言「不抛」不够 ——
    把 `os.replace` 也一起跳过的话同样不抛。
    """
    import os

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(os, "chmod", boom)

    store.save_all(
        [
            ProviderConfig(
                id="acme",
                label="Acme",
                base_url="https://api.acme.test/v1",
                api_key="sk-acme-1234567890",
            )
        ]
    )

    loaded = store.load_all()
    assert [c.id for c in loaded] == ["acme"]
    assert loaded[0].api_key == "sk-acme-1234567890"
    # 临时文件不能留下（否则下次保存会和残留文件打架）
    assert list(store.providers_path().parent.glob("*.tmp")) == []


# ---------- 渠道展示顺序（W12-C2）----------


def _two_providers() -> list[store.ProviderConfig]:
    return [
        store.ProviderConfig(
            id="acme", label="Acme", base_url="https://acme.test/v1", models=["m1"]
        ),
        store.ProviderConfig(
            id="beta", label="Beta", base_url="https://beta.test/v1", models=["m2"]
        ),
    ]


def test_reorder_follows_given_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """数组顺序就是展示顺序：重排后 `load_all` 读回来的顺序必须一致。"""
    monkeypatch.setattr(store, "providers_path", lambda: tmp_path / "providers.json")
    store.save_all(_two_providers())

    ordered = store.reorder(["beta", "acme"])

    assert [c.id for c in ordered] == ["beta", "acme"]
    assert [c.id for c in store.load_all()] == ["beta", "acme"]


@pytest.mark.parametrize(
    "ids",
    [["beta"], ["acme", "gamma"], ["acme", "acme"]],
    ids=["missing", "unknown", "duplicate"],
)
def test_reorder_rejects_invalid_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: list[str]
) -> None:
    """缺、多、重三种写坏都不能落盘，原顺序必须保持。"""
    monkeypatch.setattr(store, "providers_path", lambda: tmp_path / "providers.json")
    store.save_all(_two_providers())

    with pytest.raises(ConfigError):
        store.reorder(ids)

    assert [c.id for c in store.load_all()] == ["acme", "beta"]
