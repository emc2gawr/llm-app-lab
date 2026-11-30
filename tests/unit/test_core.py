"""W1-D4：核心模块单元测试（配置 / 异常）。不联网、不花钱、跑得快。"""

from __future__ import annotations

import pytest

from lab.core.config import get_settings
from lab.core.errors import (
    AppError,
    ConfigError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitError,
)


# ---------- config：环境变量优先于 .env，SecretStr 不明文 ----------
def test_settings_loads_without_any_llm_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """W12：模型不再来自 `.env`，所以没有任何 LLM_* 变量时 `Settings()` 也必须能构造。

    这条是回归护栏：把 `llm_api_key` 加回必填字段会立刻在这里炸。
    """
    for name in ("LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()

    settings = get_settings()

    assert not hasattr(settings, "llm_api_key")
    assert not hasattr(settings, "llm_model")

    get_settings.cache_clear()


def test_settings_loads_and_masks_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBEDDING_API_KEY", "sk-test-123")
    get_settings.cache_clear()

    settings = get_settings()

    # SecretStr 打印时应是掩码，不会泄露明文
    assert settings.embedding_api_key is not None
    assert "sk-test-123" not in str(settings.embedding_api_key)
    assert settings.embedding_api_key.get_secret_value() == "sk-test-123"

    get_settings.cache_clear()


# ---------- errors：code / 继承关系 / __str__ 格式 ----------
def test_app_error_str_without_detail() -> None:
    err = AppError("boom")
    assert str(err) == "[app_error] boom"


def test_app_error_str_with_detail() -> None:
    err = ProviderTimeoutError("超时", detail="read timed out")
    assert err.code == "provider_timeout"
    assert str(err) == "[provider_timeout] 超时 | read timed out"


def test_error_hierarchy_and_codes() -> None:
    assert issubclass(ProviderTimeoutError, ProviderError)
    assert issubclass(ProviderError, AppError)
    assert issubclass(ConfigError, AppError)
    assert RateLimitError.code == "rate_limit"
