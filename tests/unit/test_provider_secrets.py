"""provider 主密钥与落盘加密的单元测试：AAD 绑定、篡改拒绝、旧明文兼容、密钥文件 0600。"""

from __future__ import annotations

import base64
import stat

import pytest

from lab.core.errors import ConfigError
from lab.providers import secrets


def _env_key(monkeypatch: pytest.MonkeyPatch) -> bytes:
    key = b"k" * 32
    monkeypatch.setenv(secrets.KEY_ENV, base64.urlsafe_b64encode(key).decode())
    return key


def test_roundtrip_returns_the_plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    _env_key(monkeypatch)

    stored = secrets.encrypt_api_key("acme", "sk-acme-1234567890")

    assert stored.startswith(secrets.CIPHER_PREFIX)
    assert "sk-acme" not in stored
    assert secrets.decrypt_api_key("acme", stored) == "sk-acme-1234567890"


def test_ciphertext_is_bound_to_the_provider_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 A 家的密文抄到 B 家记录上必须解不开，而不是拿别人的 key 发请求。"""
    _env_key(monkeypatch)
    stored = secrets.encrypt_api_key("acme", "sk-acme")

    with pytest.raises(secrets.KeyDecryptError):
        secrets.decrypt_api_key("globex", stored)


def test_tampered_ciphertext_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _env_key(monkeypatch)
    stored = secrets.encrypt_api_key("acme", "sk-acme")
    broken = stored[:-1] + ("A" if stored[-1] != "A" else "B")

    with pytest.raises(secrets.KeyDecryptError):
        secrets.decrypt_api_key("acme", broken)


def test_plaintext_passes_through_for_old_files(monkeypatch: pytest.MonkeyPatch) -> None:
    _env_key(monkeypatch)

    assert secrets.decrypt_api_key("acme", "sk-old-plain") == "sk-old-plain"


def test_empty_key_stays_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    _env_key(monkeypatch)

    assert secrets.encrypt_api_key("acme", "") == ""


def test_key_file_is_created_once_with_0600(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    monkeypatch.delenv(secrets.KEY_ENV, raising=False)
    path = tmp_path / "data" / "provider.key"  # type: ignore[operator]
    monkeypatch.setattr(secrets, "key_path", lambda: path)

    first = secrets.load_key()
    second = secrets.load_key()

    assert first == second
    assert len(first) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_invalid_env_key_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(secrets.KEY_ENV, "not-base64!!")
    with pytest.raises(ConfigError):
        secrets.load_key()

    monkeypatch.setenv(secrets.KEY_ENV, base64.urlsafe_b64encode(b"short").decode())
    with pytest.raises(ConfigError):
        secrets.load_key()
