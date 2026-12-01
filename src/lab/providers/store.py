"""设置页二期：自定义 OpenAI 兼容 provider 的**运行期注册表**。

为什么落 `data/providers.json` 而不是数据库：
1. `data/` 已经是本仓「运行期产物」的既定位置（`rag/upload.py` 落 `data/uploads/`），
   并且被 `.gitignore` 排除 —— 密钥不会跟着 `git add .` 进版本库；
2. 免 Alembic 迁移：这是**配置**不是业务数据，没有外键、没有事务、没有并发写；
3. 一个 JSON 文件可以手工打开看、手工备份、手工改回，排障成本最低。

密钥是**明文**落盘。这和 `.env` 是同一个威胁模型（同一台机器、同一个 OS 用户、
同样是明文），所以没有变差；真正的边界是三条：**不进版本库**（`.gitignore`）、
**不回传浏览器**（`to_public()` 只给末四位）、**不进日志**（本模块不打印密钥）。

写盘是原子的（临时文件 + `os.replace`）：半截 JSON 会让下一次启动读不出 provider，
而这类故障发生的时间点恰好是「刚保存完、正要去用」，最难联想到是文件坏了。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lab.core.errors import ConfigError
from lab.paths import app_data_dir

#: provider id 的格式：小写字母开头，之后小写字母 / 数字 / 连字符，最长 32。
#: 它同时是模型前缀（`acme-gateway/gpt-4o-mini`），所以不能有 `/`、空格和大写
#: ——大写会在 `parse_model` 里变成「未知 provider」，用户看到的是「配置无效」而不是「拼错了」。
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

#: 内置 provider 名。自定义 provider **不能**占用它们。
#:
#: W12 之前这条是安全边界：那时 `.env` 里有真实的 `LLM_API_KEY`，有人手写一条
#: `deepseek` 到 providers.json 就能劫持 `deepseek/xxx` 请求、把我们的 key 发到
#: 别人的服务器。现在 `.env` 里没有 key 了，占这个名字不再有危害 —— 但仍然禁止：
#: 用户自建的 `deepseek` 和内置语义混淆，排查「请求到底发到哪台服务器」时会多
#: 一层歧义，而限制一个名字几乎零成本。
RESERVED_IDS: frozenset[str] = frozenset({"mock"})

#: 协议名同时是「请求怎么拼」的开关（见 `lab.providers.registry.build_provider`）。
#: - `openai-chat`：`POST {base}/chat/completions`，OpenAI / DeepSeek / vLLM / 中转站；
#: - `anthropic-messages`：`POST {base}/v1/messages`，Anthropic 官方与兼容网关。
#: 字段留着而不是省掉：老文件里缺这个键时按 `ProviderConfig.protocol` 的默认值读。
PROTOCOL_OPENAI_CHAT = "openai-chat"
PROTOCOL_ANTHROPIC = "anthropic-messages"

SUPPORTED_PROTOCOLS: frozenset[str] = frozenset({PROTOCOL_OPENAI_CHAT, PROTOCOL_ANTHROPIC})

#: 余额查询的预设。每家的账单接口形状不同，用户只需要选一个名字：
#: - `openai-billing`：one-api / new-api 这类中转站（`/dashboard/billing/*`）；
#: - `deepseek`：DeepSeek 官方（`/user/balance`）；
#: - `custom`：自己填 URL 与 JSON 点路径。
BALANCE_PRESETS: frozenset[str] = frozenset({"openai-billing", "deepseek", "custom"})

#: 余额单位。只认美元和人民币：换算要汇率，而汇率是一个会变的、我们不负责任的
#: 数字；分开记、分开显示，界面上一目了然。
BALANCE_UNITS: frozenset[str] = frozenset({"usd", "cny"})


@dataclass
class BalanceConfig:
    """`ProviderConfig.balance`：这家 provider 的余额从哪查、怎么换算。

    为什么挂在 provider 上而不是全局配置：余额是**每把 key** 的属性（换一家
    中转站就换一个账号），而且删 provider 时它的余额配置自然跟着走，不会留下
    一条指向已删除账号的孤儿设置。

    `per_unit` 的语义是「接口返回值 ÷ per_unit = 金额」：中转站习惯用「分」，
    于是 `per_unit=100`；有些网关直接给元，就用默认的 1.0。
    """

    preset: str = "openai-billing"
    unit: str = "usd"
    #: 仅 `custom` 用：留空表示直接请求 `base_url`；相对路径会拼在后面。
    url: str = ""
    #: 仅 `custom` 用：JSON 点路径，例如 `data.balance`；留空表示顶层就是数字。
    path: str = ""
    #: 返回值 ÷ per_unit = 金额（见类 docstring）。
    per_unit: float = 1.0

    def validate(self) -> None:
        if self.preset not in BALANCE_PRESETS:
            raise ConfigError(
                f"不支持的余额查询方式: {self.preset}",
                detail=f"支持：{', '.join(sorted(BALANCE_PRESETS))}",
            )
        if self.unit not in BALANCE_UNITS:
            raise ConfigError(
                f"不支持的余额单位: {self.unit}",
                detail=f"支持：{', '.join(sorted(BALANCE_UNITS))}",
            )
        self.url = (self.url or "").strip()
        # 允许相对路径（`/credits`）：账单接口挂在网关根上，用户已经填了
        # `base_url`，再强迫他写一遍完整地址只会多一个出错的地方。
        if self.url and not self.url.startswith(("http://", "https://", "/")):
            raise ConfigError(
                "余额接口地址要么是完整 URL，要么以 / 开头（相对 base_url）",
                detail=self.url,
            )
        self.path = (self.path or "").strip()
        try:
            self.per_unit = float(self.per_unit)
        except (TypeError, ValueError) as exc:
            raise ConfigError("余额换算比例必须是数字", detail=str(self.per_unit)) from exc
        if self.per_unit <= 0:
            raise ConfigError("余额换算比例必须大于 0", detail=str(self.per_unit))

    def to_public(self) -> dict[str, Any]:
        """给浏览器的形态。这里面没有密钥，所以和落盘形态可以完全一样。"""
        return self.to_file()

    def to_file(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "unit": self.unit,
            "url": self.url,
            "path": self.path,
            "per_unit": self.per_unit,
        }


def _coerce_balance(raw: object) -> BalanceConfig | None:
    """`balance` 是可选子对象；缺键 / 不是对象 / 写坏了都按「没配」处理。

    为什么不抛：`provider` 整体已经能用（模型照常调），只是查不了余额。
    为一个旁路功能让整条 provider 记录读不出来，是拿主功能换附属功能。
    """
    if not isinstance(raw, dict):
        return None
    raw_per_unit = raw.get("per_unit")
    per_unit = float(raw_per_unit) if isinstance(raw_per_unit, (int, float)) else 1.0
    budget = BalanceConfig(
        preset=str(raw.get("preset") or "openai-billing"),
        unit=str(raw.get("unit") or "usd"),
        url=str(raw.get("url") or ""),
        path=str(raw.get("path") or ""),
        per_unit=per_unit,
    )
    if budget.preset not in BALANCE_PRESETS or budget.unit not in BALANCE_UNITS:
        return None
    if budget.url and not budget.url.startswith(("http://", "https://", "/")):
        return None
    return budget


#: 一个 provider 最多挂多少个模型（防手滑粘贴一整份大目录）。
MAX_MODELS = 200

#: 密钥提示的长度：只露末 4 位。
_KEY_HINT_TAIL = 4


def providers_path() -> Path:
    """运行期数据目录下的 `providers.json`（见 `lab.paths.app_data_dir`）。

    仍然是**函数**而不是模块级常量：测试靠 monkeypatch 这个名字指向 tmp_path
    来隔离（`tests/unit/test_provider_store.py`），常量就替换不掉了。
    """
    return app_data_dir() / "providers.json"


def key_hint(api_key: str) -> str:
    """`sk-abcdef...1234` -> `sk-…1234`；太短就整串打码。

    为什么不给前 6 位：有些中转站的 key 前缀就带账号编号，露出来等于泄一半。
    """
    if not api_key:
        return ""
    if len(api_key) <= _KEY_HINT_TAIL:
        return "…"
    return f"{api_key[:3]}…{api_key[-_KEY_HINT_TAIL:]}"


@dataclass
class ProviderConfig:
    """一个自定义 provider。`api_key` 只存在于服务端内存/文件，永不进响应。"""

    id: str
    label: str
    base_url: str
    protocol: str = PROTOCOL_OPENAI_CHAT
    api_key: str = ""
    models: list[str] = field(default_factory=list)
    created_at: int = 0
    #: 可选的余额查询配置（W13）。`None` = 不查询，nothing else changes。
    balance: BalanceConfig | None = None

    def validate(self) -> None:
        """校验并规范化；不合法就抛 `ConfigError`（路由层会翻成 400）。"""
        if not _ID_RE.match(self.id):
            raise ConfigError(
                "Provider ID 不合法",
                detail="以小写字母开头，只能包含小写字母、数字和连字符，最长 32 位",
            )
        if self.id in RESERVED_IDS:
            raise ConfigError(
                f"Provider ID 与内置 provider 冲突: {self.id}",
                detail=f"内置的不能用：{', '.join(sorted(RESERVED_IDS))}",
            )
        if self.protocol not in SUPPORTED_PROTOCOLS:
            raise ConfigError(
                f"不支持的 API 协议: {self.protocol}",
                detail=f"目前只支持：{', '.join(sorted(SUPPORTED_PROTOCOLS))}",
            )
        # 先 strip 再判空：`"   "` 是 truthy，`(label or id).strip()` 会让
        # 「全是空格」的 label 变成空串，而不是回落到 id。
        self.label = (self.label or "").strip()[:64] or self.id
        self.base_url = self.base_url.strip().rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ConfigError("API 地址必须以 http:// 或 https:// 开头", detail=self.base_url)
        if " " in self.base_url:
            raise ConfigError("API 地址里不能有空格", detail=self.base_url)
        if len(self.api_key) > 4096:
            raise ConfigError("API 密钥过长", detail=f"{len(self.api_key)} 字符")
        # 去重但保序：用户手填的模型顺序就是他心里的顺序。
        seen: set[str] = set()
        cleaned: list[str] = []
        for model in self.models:
            name = str(model).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            cleaned.append(name)
        if len(cleaned) > MAX_MODELS:
            raise ConfigError(
                f"模型数量过多: {len(cleaned)}",
                detail=f"单个 provider 最多 {MAX_MODELS} 个",
            )
        self.models = cleaned
        if not self.created_at:
            self.created_at = int(time.time())
        if self.balance is not None:
            self.balance.validate()

    def to_public(self) -> dict[str, Any]:
        """给浏览器的形态：**没有 api_key**，只有一个末四位提示。"""
        return {
            "id": self.id,
            "label": self.label,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "has_key": bool(self.api_key),
            "key_hint": key_hint(self.api_key),
            "models": list(self.models),
            "created_at": self.created_at,
            "balance": self.balance.to_public() if self.balance is not None else None,
        }

    def to_file(self) -> dict[str, Any]:
        """落盘的形态：含 api_key（明文）。"""
        return {
            "id": self.id,
            "label": self.label,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "api_key": self.api_key,
            "models": list(self.models),
            "created_at": self.created_at,
            "balance": self.balance.to_file() if self.balance is not None else None,
        }


def _coerce(raw: object) -> ProviderConfig | None:
    """把一条 JSON 记录变成 `ProviderConfig`；坏记录返回 None 而不是整份文件报废。

    为什么容忍坏记录：手改文件时多一个逗号、少一个引号是常态。整份文件读不出来
    等于所有自定义 provider 一起消失，用户会以为「界面把我的配置吃了」。
    """
    if not isinstance(raw, dict):
        return None
    provider_id = raw.get("id")
    if not isinstance(provider_id, str):
        return None
    models = raw.get("models")
    return ProviderConfig(
        id=provider_id,
        label=str(raw.get("label") or provider_id),
        base_url=str(raw.get("base_url") or ""),
        protocol=str(raw.get("protocol") or PROTOCOL_OPENAI_CHAT),
        api_key=str(raw.get("api_key") or ""),
        models=[str(m) for m in models] if isinstance(models, list) else [],
        created_at=int(raw.get("created_at") or 0),
        balance=_coerce_balance(raw.get("balance")),
    )


def load_all() -> list[ProviderConfig]:
    """读全部自定义 provider。

    文件不存在 = 空列表（首次启动的正常状态，不是错误）。
    文件损坏 = 空列表 + 不打日志（本模块不持有 logger；上层 `/admin/providers`
    会返回空列表，用户可以在界面里重新建一遍，比一个起不来的服务好）。
    """
    path = providers_path()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    raw_items = data.get("providers")
    if not isinstance(raw_items, list):
        return []
    result: list[ProviderConfig] = []
    seen: set[str] = set()
    for item in raw_items:
        config = _coerce(item)
        # 跳过非法 / 重复 / 占用内置名的记录：这些在写入口就会被拒，
        # 但文件是可以手改的，读的时候也要守住同一条底线。
        if config is None or config.id in seen or config.id in RESERVED_IDS:
            continue
        if not _ID_RE.match(config.id):
            continue
        seen.add(config.id)
        result.append(config)
    return result


def save_all(providers: list[ProviderConfig]) -> None:
    """原子写回整份文件（0600）。"""
    path = providers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "providers": [p.to_file() for p in providers]}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    # 先改权限再改名：改名之后到 chmod 之间有个窗口，别人可能读到 0644 的文件。
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        # Windows / 挂载盘可能不支持 POSIX 权限位。这不是致命错误：
        # 文件仍然只有本用户能写到（父目录权限挡着），只是组/其他用户可读。
        pass
    os.replace(tmp, path)


def get_one(provider_id: str) -> ProviderConfig | None:
    for config in load_all():
        if config.id == provider_id:
            return config
    return None


def upsert(config: ProviderConfig) -> None:
    """新建或整体替换一个 provider。调用前必须已经 `validate()`。"""
    providers = load_all()
    for index, existing in enumerate(providers):
        if existing.id == config.id:
            providers[index] = config
            break
    else:
        providers.append(config)
    save_all(providers)


def delete(provider_id: str) -> bool:
    """删掉一个 provider；返回是否真的删到了。"""
    providers = load_all()
    remaining = [p for p in providers if p.id != provider_id]
    if len(remaining) == len(providers):
        return False
    save_all(remaining)
    return True


def reorder(ids: list[str]) -> list[ProviderConfig]:
    """按传入顺序重排整份文件，返回新顺序。

    `providers.json` 的数组顺序就是展示顺序（控制台渠道页、`/v1/models`、
    对话页模型选择器都按 `load_all()` 的顺序渲染），所以这里不新增字段，
    只重排数组。

    三个失败都要在写盘**之前**拦住，而不是写出半份清单：
    - 未知 id：可能刚被别的页面删掉，猜它该排哪只会制造矛盾；
    - 漏了 id：调用方拿的是旧清单，直接按它写回会悄悄丢掉新加的 provider；
    - 重复 id：一个 provider 只能出现一次，重复会让「排在前面」失去意义。
    """
    current = load_all()
    by_id = {config.id: config for config in current}
    if len(ids) != len(set(ids)):
        raise ConfigError("顺序里有重复的 provider")
    unknown = [provider_id for provider_id in ids if provider_id not in by_id]
    if unknown:
        raise ConfigError(
            f"顺序里有不存在的 provider: {', '.join(unknown)}",
            detail="刷新页面后重试",
        )
    wanted = set(ids)
    missing = [config.id for config in current if config.id not in wanted]
    if missing:
        raise ConfigError(
            f"顺序里缺少 provider: {', '.join(missing)}",
            detail="刷新页面后重试",
        )
    ordered = [by_id[provider_id] for provider_id in ids]
    save_all(ordered)
    return ordered


def all_model_ids() -> list[str]:
    """全部自定义模型的 `provider/model` 全名，按 provider 顺序展开。"""
    result: list[str] = []
    for config in load_all():
        result.extend(f"{config.id}/{name}" for name in config.models)
    return result


__all__ = [
    "BALANCE_PRESETS",
    "BALANCE_UNITS",
    "MAX_MODELS",
    "BalanceConfig",
    "RESERVED_IDS",
    "PROTOCOL_ANTHROPIC",
    "PROTOCOL_OPENAI_CHAT",
    "SUPPORTED_PROTOCOLS",
    "ProviderConfig",
    "all_model_ids",
    "delete",
    "get_one",
    "key_hint",
    "load_all",
    "providers_path",
    "reorder",
    "save_all",
    "upsert",
]
