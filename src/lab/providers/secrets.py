"""provider 密钥的落盘加密：AES-GCM + 独立 0600 主密钥，`LAB_PROVIDER_KEY` 可覆盖。

主密钥不和 `providers.json` 放在一起：备份、误提交 `data/` 这类事故不能把密文和密钥一起漏出去。
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from lab.core.errors import ConfigError
from lab.paths import app_data_dir

#: 环境变量覆盖：容器里没有可写数据目录、或不想让主密钥落盘时用（base64 编码的 32 字节）。
KEY_ENV = "LAB_PROVIDER_KEY"

#: 密文前缀：旧文件里的明文不带它，读的时候据此判断要不要迁移。
CIPHER_PREFIX = "v1:"

_NONCE_BYTES = 12
_KEY_BYTES = 32


class KeyDecryptError(RuntimeError):
    """主密钥换了或密文被改过：provider 记录还在，但那条密钥读不出来了。"""


def key_path() -> Path:
    """主密钥文件位置；测试靠 monkeypatch 它隔离，所以是函数而不是常量。"""
    return app_data_dir() / "provider.key"


def _decode_env(raw: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception as exc:  # noqa: BLE001 - 环境变量是外部输入，统一归成配置错误
        raise ConfigError("LAB_PROVIDER_KEY 不是合法的 base64", detail=str(exc)) from exc
    if len(key) != _KEY_BYTES:
        raise ConfigError("LAB_PROVIDER_KEY 长度不对", detail="需要 32 字节（base64 编码）")
    return key


def load_key() -> bytes:
    """优先环境变量，其次密钥文件；都没有就生成一把并 0600 落盘。"""
    raw = os.environ.get(KEY_ENV, "").strip()
    if raw:
        return _decode_env(raw)

    path = key_path()
    try:
        existing = path.read_bytes()
    except FileNotFoundError:
        existing = b""
    except OSError as exc:
        raise ConfigError("读不到 provider 主密钥文件", detail=str(exc)) from exc
    if existing:
        if len(existing) != _KEY_BYTES:
            raise ConfigError("provider 主密钥文件损坏", detail=f"{path} 应是 {_KEY_BYTES} 字节")
        return existing

    key = os.urandom(_KEY_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    # 先建 0600 的临时文件再改名：改名之后才 chmod 会留下一个别人可读的窗口。
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    os.replace(tmp, path)
    return key


def _aad(provider_id: str) -> bytes:
    # AAD 绑 provider id：把 A 家的密文抄到 B 家记录上会解密失败，而不是「拿别人的 key 发请求」。
    return f"lab-provider-key-v1:{provider_id}".encode()


def encrypt_api_key(provider_id: str, api_key: str) -> str:
    """明文 -> `v1:<base64(nonce+密文)>`；空串原样返回（表示「没配」）。"""
    if not api_key:
        return ""
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(load_key()).encrypt(nonce, api_key.encode("utf-8"), _aad(provider_id))
    return CIPHER_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def decrypt_api_key(provider_id: str, stored: str) -> str:
    """`v1:...` -> 明文；兼容旧明文（原样返回）。解不开抛 `KeyDecryptError`。"""
    if not stored.startswith(CIPHER_PREFIX):
        return stored
    raw = stored[len(CIPHER_PREFIX) :]
    try:
        blob = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        nonce, sealed = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
        return AESGCM(load_key()).decrypt(nonce, sealed, _aad(provider_id)).decode("utf-8")
    except KeyDecryptError:
        raise
    except Exception as exc:  # noqa: BLE001 - 密文/主密钥/编码任一不对都归一成同一句
        raise KeyDecryptError(
            "无法解密 provider 密钥：主密钥变了，或 providers.json 被改过"
        ) from exc
