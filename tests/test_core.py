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
def test_settings_loads_and_masks_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test-123")
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.llm_model == "deepseek-flash"
    # SecretStr 打印时应是掩码，不会泄露明文
    assert "sk-test-123" not in str(settings.llm_api_key)
    assert settings.llm_api_key.get_secret_value() == "sk-test-123"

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
