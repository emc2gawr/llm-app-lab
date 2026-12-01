"""「向量与精排」的运行期覆盖（落 `data/rag.json`）：改完下一个请求生效，不必重启。

坏文件降级成 `.env` 的值并只记 warning；`embedding_dim` 由数据库迁移决定，这里永不覆盖。
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from lab.core.config import Settings, get_settings
from lab.core.errors import InvalidRagSettings
from lab.paths import app_data_dir

logger = logging.getLogger(__name__)

#: 文件格式版本；目前只有 1，读时不做版本分支。
RAG_SETTINGS_VERSION: Final[int] = 1

#: 允许的取值，与 `lab.core.config` 的 `Literal` 一致。
#: `model_copy(update=...)` 不校验，非法值必须在这一层拦成 422，否则请求路径上 500。
EMBEDDING_PROVIDERS: Final[tuple[str, ...]] = ("api", "local", "hash")
RERANK_PROVIDERS: Final[tuple[str, ...]] = ("api", "local")

#: 与 `Settings.rerank_candidates` 的 `Field(20, ge=1, le=100)` 对齐。
MIN_RERANK_CANDIDATES: Final[int] = 1
MAX_RERANK_CANDIDATES: Final[int] = 100

#: 故意不认的键：写进来不报错但不生效（维度由数据库迁移决定）。
IGNORED_FIELDS: Final[frozenset[str]] = frozenset({"embedding_dim", "dim"})

#: 固定字段顺序：`overridden_fields`、落盘与报错都靠它，保证输出可 diff。
FIELD_NAMES: Final[tuple[str, ...]] = (
    "embedding_provider",
    "embedding_model",
    "rerank_provider",
    "rerank_model",
    "rerank_candidates",
    "rerank_enabled",
)

_STRING_FIELDS: Final[frozenset[str]] = frozenset(
    {"embedding_provider", "embedding_model", "rerank_provider", "rerank_model"}
)


def settings_path() -> Path:
    """覆盖文件的位置。**函数不是常量**：测试靠 monkeypatch 它把文件指到 tmp_path。"""
    return app_data_dir() / "rag.json"


@dataclass(frozen=True)
class RagOverrides:
    """`data/rag.json` 的内容；字段可空，`None` = 没覆盖、走 `.env`（不是空值）。"""

    embedding_provider: str | None = None
    embedding_model: str | None = None
    rerank_provider: str | None = None
    rerank_model: str | None = None
    rerank_candidates: int | None = None
    rerank_enabled: bool | None = None

    @classmethod
    def empty(cls) -> RagOverrides:
        """没有任何覆盖（等价于「全部走 `.env`」）。"""
        return cls()

    def to_payload(self) -> dict[str, Any]:
        """落盘用的形状：固定键 + 固定顺序 + 版本号。"""
        payload: dict[str, Any] = {"version": RAG_SETTINGS_VERSION}
        for name in FIELD_NAMES:
            payload[name] = getattr(self, name)
        return payload


def _field_problem(name: str, value: Any) -> str | None:
    """检查单字段类型；类型错让整份文件失效，取值错只忽略该字段。"""
    if value is None:
        return None
    if name in _STRING_FIELDS:
        return None if isinstance(value, str) else f"{name} 不是字符串"
    if name == "rerank_candidates":
        # bool 是 int 的子类：`true` 不能悄悄当成 1。
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{name} 不是整数"
        return None
    if name == "rerank_enabled":
        return None if isinstance(value, bool) else f"{name} 不是布尔值"
    return f"{name} 不是认识的字段"


def load_with_problem() -> tuple[RagOverrides, str | None]:
    """读覆盖文件，返回 `(覆盖, 问题描述)`；任何情况下都不抛异常。

    坏文件（非 JSON / 顶层非对象 / 字段类型不对 / 读不了）降级成「没有任何覆盖」，且不修复、
    不重写 —— 手改内容被悄悄覆盖比报错更难查。
    """
    path = settings_path()
    if not path.exists():
        return RagOverrides.empty(), None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return RagOverrides.empty(), f"读不了 {path}：{type(exc).__name__}: {exc}"
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        return RagOverrides.empty(), f"{path} 不是合法 JSON（第 {exc.lineno} 行）：{exc.msg}"
    if not isinstance(raw, dict):
        return RagOverrides.empty(), f"{path} 的顶层应该是对象，实际是 {type(raw).__name__}"
    values: dict[str, Any] = {}
    for name in FIELD_NAMES:
        value = raw.get(name)
        problem = _field_problem(name, value)
        if problem is not None:
            return RagOverrides.empty(), f"{path} 的 {problem}"
        values[name] = value
    return RagOverrides(**values), None


def load() -> RagOverrides:
    """读覆盖；文件有问题时记一条 warning 并当作「没有覆盖」。"""
    overrides, problem = load_with_problem()
    if problem is not None:
        logger.warning("向量与精排覆盖文件有问题，按全部走 .env 处理：%s", problem)
    return overrides


def _validated(overrides: RagOverrides) -> RagOverrides:
    """写入前校验取值，非法就抛 `InvalidRagSettings`（HTTP 422），别让它进文件。"""
    provider = overrides.embedding_provider
    if provider is not None and provider not in EMBEDDING_PROVIDERS:
        raise InvalidRagSettings(
            f"embedding_provider 只能是 {' / '.join(EMBEDDING_PROVIDERS)}，收到 {provider!r}",
            detail="`.env` 里的 EMBEDDING_PROVIDER 取值见 .env.example",
        )
    rerank_provider = overrides.rerank_provider
    if rerank_provider is not None and rerank_provider not in RERANK_PROVIDERS:
        raise InvalidRagSettings(
            f"rerank_provider 只能是 {' / '.join(RERANK_PROVIDERS)}，收到 {rerank_provider!r}",
            detail="`.env` 里的 RERANK_PROVIDER 取值见 .env.example",
        )
    for name in ("embedding_model", "rerank_model"):
        value = getattr(overrides, name)
        if value is not None and not value.strip():
            raise InvalidRagSettings(
                f"{name} 不能是空串",
                detail="想回落到 .env 就传 null（清掉这条覆盖），而不是传空串",
            )
    candidates = overrides.rerank_candidates
    if candidates is not None:
        if isinstance(candidates, bool) or not isinstance(candidates, int):
            raise InvalidRagSettings(f"rerank_candidates 必须是整数，收到 {candidates!r}")
        if not MIN_RERANK_CANDIDATES <= candidates <= MAX_RERANK_CANDIDATES:
            raise InvalidRagSettings(
                f"rerank_candidates 必须在 {MIN_RERANK_CANDIDATES}..{MAX_RERANK_CANDIDATES} 之间，"
                f"收到 {candidates}",
                detail="与 Settings.rerank_candidates 的 ge=1 / le=100 对齐",
            )
    enabled = overrides.rerank_enabled
    if enabled is not None and not isinstance(enabled, bool):
        raise InvalidRagSettings(f"rerank_enabled 必须是布尔值，收到 {enabled!r}")
    return overrides


def _write(overrides: RagOverrides) -> None:
    """原子写：先写同目录的临时文件再 `os.replace`，进程中途被杀也不会留半截 JSON。"""
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(overrides.to_payload(), ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save(overrides: RagOverrides) -> RagOverrides:
    """整份替换（校验 → 原子写 → 返回写进去的值）。"""
    written = _validated(overrides)
    _write(written)
    return written


def set_fields(**fields: Any) -> RagOverrides:
    """局部修改：只改传进来的字段；传 `None` 表示清掉这条覆盖（回落 `.env`）。"""
    unknown = sorted(set(fields) - set(FIELD_NAMES))
    if unknown:
        raise TypeError(f"set_fields 收到不认识的字段：{unknown}")
    current = load()
    values: dict[str, Any] = {name: getattr(current, name) for name in FIELD_NAMES}
    values.update(fields)
    return save(RagOverrides(**values))


def clear() -> RagOverrides:
    """删掉整份覆盖，全部回落 `.env`；文件不存在即「没有任何覆盖」。"""
    settings_path().unlink(missing_ok=True)
    return RagOverrides.empty()


def overridden_fields(overrides: RagOverrides) -> list[str]:
    """哪些字段被 `data/rag.json` 覆盖了（界面用它标「来自运行期设置」）。"""
    return [name for name in FIELD_NAMES if getattr(overrides, name) is not None]


def effective_settings(settings: Settings | None = None) -> Settings:
    """把覆盖叠到 `.env` 的 `Settings` 上，返回新对象（不改入参，也不重新构造 Settings）。

    `model_copy(update=...)` 不校验：非法枚举忽略并记 warning、候选数 clamp 到 1..100，
    绝不把非法值交给下游 `make_embedder`（否则变成请求路径上的 500）。`embedding_dim` 永不覆盖。
    """
    base = settings if settings is not None else get_settings()
    overrides, problem = load_with_problem()
    if problem is not None:
        logger.warning("向量与精排覆盖文件有问题，按全部走 .env 处理：%s", problem)

    updates: dict[str, Any] = {}

    provider = overrides.embedding_provider
    if provider is not None:
        if provider in EMBEDDING_PROVIDERS:
            updates["embedding_provider"] = provider
        else:
            logger.warning(
                "data/rag.json 里的 embedding_provider=%r 不认识（可选 %s），忽略这一条",
                provider,
                " / ".join(EMBEDDING_PROVIDERS),
            )
    resolved_embedding_provider = updates.get("embedding_provider", base.embedding_provider)
    if overrides.embedding_model is not None:
        # 真正干活的字段取决于 provider：provider=local 时用的是 local_embedding_model，
        # 改错字段的后果是「界面改了模型、检索还用旧模型」且不报错。
        key = (
            "local_embedding_model" if resolved_embedding_provider == "local" else "embedding_model"
        )
        updates[key] = overrides.embedding_model

    rerank_provider = overrides.rerank_provider
    if rerank_provider is not None:
        if rerank_provider in RERANK_PROVIDERS:
            updates["rerank_provider"] = rerank_provider
        else:
            logger.warning(
                "data/rag.json 里的 rerank_provider=%r 不认识（可选 %s），忽略这一条",
                rerank_provider,
                " / ".join(RERANK_PROVIDERS),
            )
    resolved_rerank_provider = updates.get("rerank_provider", base.rerank_provider)
    if overrides.rerank_model is not None:
        key = "local_rerank_model" if resolved_rerank_provider == "local" else "rerank_model"
        updates[key] = overrides.rerank_model

    if overrides.rerank_candidates is not None:
        candidates = overrides.rerank_candidates
        clamped = max(MIN_RERANK_CANDIDATES, min(MAX_RERANK_CANDIDATES, candidates))
        if clamped != candidates:
            logger.warning(
                "data/rag.json 里的 rerank_candidates=%s 超出 %d..%d，按 %d 用",
                candidates,
                MIN_RERANK_CANDIDATES,
                MAX_RERANK_CANDIDATES,
                clamped,
            )
        updates["rerank_candidates"] = clamped

    if overrides.rerank_enabled is not None:
        updates["rerank_enabled"] = overrides.rerank_enabled

    # embedding_dim 永不覆盖：它是 DDL（vector(1024)）的一部分，改配置只会在入库时炸。
    if not updates:
        return base
    return base.model_copy(update=updates)


__all__ = [
    "EMBEDDING_PROVIDERS",
    "FIELD_NAMES",
    "IGNORED_FIELDS",
    "MAX_RERANK_CANDIDATES",
    "MIN_RERANK_CANDIDATES",
    "RAG_SETTINGS_VERSION",
    "RERANK_PROVIDERS",
    "RagOverrides",
    "clear",
    "effective_settings",
    "load",
    "load_with_problem",
    "overridden_fields",
    "save",
    "set_fields",
    "settings_path",
]
