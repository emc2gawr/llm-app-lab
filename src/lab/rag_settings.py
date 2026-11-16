"""W8-B3：「向量与精排」的运行期覆盖（落 `data/rag.json`）。

设置页要能改这几件事：用哪个 embedding provider、哪个 embedding 模型、用哪个
rerank provider、哪个 rerank 模型、精排候选数、精排开关。它们和工作目录一样属于
**运行期设置**，不是部署配置，所以单独落一个文件，而不是让用户去改 `.env` 再重启：

1. `.env` 是部署配置。改它必须重启进程，而这里的目标是「改完下一个请求就生效」
   —— 用户是在界面里点保存，不是在服务器上 vim。
2. 回滚语义不同。`.env` 回滚 = 恢复到上一次部署的状态；`rag.json` 回滚 = 换回上一个
   模型。混在一起以后，「恢复到之前」这句话就没人敢执行了。
3. `.env` 里放用户输入要处理引号、换行、转义，而模型名经常带 `/` 与 `.`
   （`text-embedding-v3`、`qwen/qwen3-embedding`），靠人工编辑的出错面太大。

为什么不塞进 `data/settings.json`（那里已经有工作目录）：

1. 那个文件的形状被两条**全等断言**钉住了
   （`tests/api/test_api_settings.py::test_get_settings_reports_unset` 与
   `tests/unit/test_workspace.py::test_saved_file_is_plain_json_with_version`），
   往里加键会让「读工作目录」这种完全无关的地方先红。
2. 两者的失败方式不同。`settings.json` 坏了 → 文件工具不注册，用户立刻发现；
   `rag.json` 坏了 → 降级成 `.env` 的值，检索仍然可用，只是模型可能不是用户挑的。
   一个文件一种坏法，排查时不用同时怀疑两件事。

结构与 `lab.workspace` 保持一致（本项目对「落 `data/` 的运行期配置」的既定范式）：
`settings_path()` 是**函数**（测试 monkeypatch 到 tmp_path）、原子写（临时文件 +
`os.replace`）、坏文件降级而不报废、`load_with_problem()` 把「值」和「问题」一起返回。
**不 chmod**：这里没有密钥，强制 0600 只会让换 OS 用户跑变成手工 chmod 的坑。

**维度不在这里改**：`chunks.embedding` 是迁移里写死的 `vector(1024)`
（`lab.db.models.EMBEDDING_DIM`），换维度要新增迁移并重灌全部向量。所以
`effective_settings()` **永远不覆盖 `embedding_dim`**，手写在这个文件里的
`embedding_dim` 会被忽略（见 `IGNORED_FIELDS`），界面拿响应里的 `dim` 显示。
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

#: 文件格式版本。目前只有 1；读的时候不做版本分支（没有历史版本要迁移），
#: 写的时候带上是为了让手改的人一眼看出这是生成文件。
RAG_SETTINGS_VERSION: Final[int] = 1

#: 允许的取值，和 `lab.core.config` 里的 `Literal` 一一对应。这里再列一遍是必要的：
#: `Settings.model_copy(update=...)` **不做校验**，非法值会被原样塞进去，然后
#: `make_embedder` 在请求路径上抛一个 500。在这一层拦下来才能给出 422。
EMBEDDING_PROVIDERS: Final[tuple[str, ...]] = ("api", "local", "hash")
RERANK_PROVIDERS: Final[tuple[str, ...]] = ("api", "local")

#: 与 `Settings.rerank_candidates` 的 `Field(20, ge=1, le=100)` 对齐。
MIN_RERANK_CANDIDATES: Final[int] = 1
MAX_RERANK_CANDIDATES: Final[int] = 100

#: 这个文件里**故意不认**的键。写进来不报错（手改文件的人不该被 4xx 挡住），
#: 但也不会生效：维度由数据库迁移决定，不是运行期能改的。
IGNORED_FIELDS: Final[frozenset[str]] = frozenset({"embedding_dim", "dim"})

#: 覆盖字段的**固定顺序**：`overridden` 列表、落盘顺序、报错顺序都靠它，
#: 这样同一份配置在不同路径下产出的 JSON 与列表完全一致（便于 diff 和断言）。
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
    """`data/rag.json` 的内容。

    字段全部可空，`None` 的语义是「没覆盖，走 `.env`」——不是「设成空值」。
    这样「只改 rerank、不动 embedding」这种局部修改才有正确的默认行为。
    """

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
    """检查单个字段的**类型**（不检查取值是否在枚举里，那条留给 `effective_settings`）。

    为什么类型错误让整份文件失效、取值错误只忽略单个字段：类型不对说明文件
    结构已经不可信（可能被别的程序写过），继续信它不如退回 `.env`；而
    `embedding_provider: "dashscope"` 只是写错了一个值，其余字段仍然有参考价值。
    """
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
    """读覆盖文件：返回 `(覆盖, 问题描述)`，**任何情况下都不抛异常**。

    坏文件（不是 JSON / 顶层不是对象 / 字段类型不对 / 读不了）一律降级成
    「没有任何覆盖」，问题文本交给界面显示。这里刻意不「修复」也不「重写」坏文件：
    用户手改出来的东西，我们悄悄覆盖掉比报错更难查。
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
    """局部修改：只改传进来的字段，`**fields` 里**出现**的才动。

    `set_fields(embedding_model=None)` = 清掉这条覆盖（回落到 `.env`）；
    `set_fields()` = 什么都不改（但仍然会重写一份文件，无害）。
    """
    unknown = sorted(set(fields) - set(FIELD_NAMES))
    if unknown:
        raise TypeError(f"set_fields 收到不认识的字段：{unknown}")
    current = load()
    values: dict[str, Any] = {name: getattr(current, name) for name in FIELD_NAMES}
    values.update(fields)
    return save(RagOverrides(**values))


def clear() -> RagOverrides:
    """删掉整份覆盖，全部回落到 `.env`。

    直接 `unlink` 而不是写一份全 null 的文件：**文件不存在**是「没有任何覆盖」
    最不容易误读的表达（也对得上 `load_with_problem` 的第一个分支）。
    """
    settings_path().unlink(missing_ok=True)
    return RagOverrides.empty()


def overridden_fields(overrides: RagOverrides) -> list[str]:
    """哪些字段被 `data/rag.json` 覆盖了（界面用它标「来自运行期设置」）。"""
    return [name for name in FIELD_NAMES if getattr(overrides, name) is not None]


def effective_settings(settings: Settings | None = None) -> Settings:
    """把覆盖叠到 `.env` 出来的 `Settings` 上，返回**新对象**（不改入参）。

    `settings` 参数给「手里已经有一份 Settings」的调用方用（也方便测试对多组
    配置做断言）；不传时取进程级单例 `get_settings()` —— **不要**在这里
    `Settings()`：`.env` 只该读一次，重复构造会让 monkeypatch/缓存语义变复杂。

    `model_copy(update=...)` 不做校验，所以取值合法性全部在这一层自己判：
    非法枚举**忽略并记 warning**，候选数**clamp** 到 1..100，绝不把非法值交给
    pydantic 或下游的 `make_embedder`（那会在请求路径上变成 500）。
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
        # 关键：「真正干活的字段」取决于 provider。`EMBEDDING_PROVIDER=local` 时被调用的是
        # `local_embedding_model`，`embedding_model` 仍然是 DashScope 的默认值 ——
        # 写错那个字段的后果是「界面里改了模型，检索还用旧模型」，而且不报错。
        # （见 `lab.rag.embedding.base.Embedder.model` 的注释）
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

    # `embedding_dim` 从来不覆盖：它是数据库 DDL 的一部分（vector(1024)），
    # 只能靠新增迁移改，改配置只会让 INSERT 在很远的地方炸。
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
