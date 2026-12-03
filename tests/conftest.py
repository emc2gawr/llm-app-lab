"""整个测试套件的环境准备：不依赖开发者本机的 `.env`（hermetic tests）。

为什么需要这个文件：`Settings` 的 `env_file` 指向仓库根的 `.env`，而 `.env` 是
gitignore 的。开发机上它存在，`LLM_API_KEY` 有值，测试全绿；CI 干净机器上没有它，
任何构造 `Settings()` / `get_settings()` 的测试都会炸在

    pydantic_core.ValidationError: 1 validation error for Settings
    LLM_API_KEY  Field required

——第一次上 CI（W3-D5，run 41216789510）就因此红了 8 个测试。那不是 CI 配置错，
是测试悄悄依赖了「开发机上有真实凭据」这个隐藏前提。这里把它显式化。

为什么在 import 期设置而不是用 fixture：
    `get_settings()` 是 `lru_cache` 的，某些模块在 import 阶段就可能构造 `Settings`；
    fixture 要到第一个测试开始才执行，太晚。

为什么用 `setdefault` 而不是直接赋值：
    CI 或开发者显式传进来的环境变量优先级更高（例如临时指向另一个 base url 调试），
    这里只做兜底，不覆盖真实配置。

为什么是 `sk-test-hermetic` 而不是真实 key：
    测试全程用假 httpx / MockProvider，不该有任何一次真实网络调用。这个值一旦被
    打出去，上游会返回 401，测试立刻红——比静默花掉真金白银好。
"""

from __future__ import annotations

import atexit
import base64
import os
import shutil
import tempfile
from pathlib import Path

# 只兜底必填项。其余字段（LLM_BASE_URL / LLM_MODEL / 超时 / 并发）都有默认值，
# 在这里重复声明只会让「配置默认值改了但测试没跟上」更难发现。
os.environ.setdefault("LLM_API_KEY", "sk-test-hermetic")

# W4 的可选凭据：开发机的 `.env` 里可能真的配了 DashScope key（D18 实测用了真模型），
# 但测试必须能验证「没有 key 时也能导入/解析/切片」。空串会被
# `Settings._empty_to_none` 归一成 None，等价于"未配置"。
os.environ.setdefault("EMBEDDING_API_KEY", "")
os.environ.setdefault("OCR_API_KEY", "")
os.environ.setdefault("RERANK_API_KEY", "")

# provider 密钥落盘加密（S7）的主密钥：给固定测试值，避免用例在 data/ 下生成一把真密钥。
os.environ.setdefault("LAB_PROVIDER_KEY", base64.urlsafe_b64encode(b"0" * 32).decode())


# ---------------------------------------------------------------- 审计库隔离
#
# 问题：`audit.record()` 的默认落盘位置是 `app_data_dir() / "audit.sqlite3"`，
# 而在检出里 `app_data_dir()` 就是仓库的 `data/`。于是任何跑过 `/v1/agent/chat`
# 或 `/admin/settings/working-directory` 的测试都会往**开发机真实的审计库**里写字。
# 实测跑完一轮全套后，生产库里多出 19 条 config.change 和 8 条 approval.decide ——
# 而这个库本该只记录真实发生过的操作。
#
# 这违反上面已经立下的规矩：测试必须 hermetic，不能悄悄污染开发机的真实数据。
#
# 为什么在 import 期而不是 fixture：`record()` 是模块级函数、没有依赖注入，
# `create_app()` 也可能在 import 期建表。fixture 要到第一个测试开始才执行，太晚。
# 这与本文件顶部处理 `LLM_API_KEY` 的理由完全一致。
#
# 为什么用 `mkdtemp()` 而不是 `tmp_path`：import 期拿不到 `tmp_path`。
# 单个用例需要自己那份库时仍然可以 monkeypatch（`test_audit.py` 就自己管一份）。

_AUDIT_TMP = tempfile.mkdtemp(prefix="lab-audit-test-")
atexit.register(shutil.rmtree, _AUDIT_TMP, ignore_errors=True)


def _isolated_audit_path() -> Path:
    """测试期所有审计写入都落进这个进程专属的临时目录。"""
    return Path(_AUDIT_TMP) / "audit.sqlite3"


try:
    from lab import audit as _audit_module

    _audit_module.database_path = _isolated_audit_path
except Exception:  # pragma: no cover - 只有 lab 装不上时才会走到
    # 装不上 `lab` 的环境本来就跑不了任何用例；不要因为这个 import 让收集阶段
    # 崩掉 —— 那会把"依赖没装"报成"conftest 出错"，排查方向完全错。
    pass


# ---------------------------------------------------------------- 用量库隔离
#
# 与上面的审计库同一个问题、同一套解法：`UsageLedger.record()` 现在会旁路写
# `data/usage.sqlite3`，测试不隔离就会把假调用写进开发机的真实历史里。
# 同样在 import 期替换，因为 `create_app()` 可能在 import 期就初始化存储。

_USAGE_TMP = tempfile.mkdtemp(prefix="lab-usage-test-")
atexit.register(shutil.rmtree, _USAGE_TMP, ignore_errors=True)


def _isolated_usage_path() -> Path:
    """测试期所有用量历史都落进这个进程专属的临时目录。"""
    return Path(_USAGE_TMP) / "usage.sqlite3"


try:
    from lab import usage_store as _usage_store_module

    _usage_store_module.database_path = _isolated_usage_path
except Exception:  # pragma: no cover - 只有 lab 装不上时才会走到
    pass

# ---------------------------------------------------------------- provider 注册表隔离
#
# 同上：`providers.json` 也在 `app_data_dir()` 下，测试里任何一次保存都会覆写开发机
# 的真实 provider 配置。实测跑一轮全套后，真实密钥的密文被测试主密钥重写，用户配置
# 的 provider 全部解不开。

_PROVIDERS_TMP = tempfile.mkdtemp(prefix="lab-providers-test-")
atexit.register(shutil.rmtree, _PROVIDERS_TMP, ignore_errors=True)


def _isolated_providers_path() -> Path:
    """测试期 provider 注册表落进进程专属临时目录，不碰 data/providers.json。"""
    return Path(_PROVIDERS_TMP) / "providers.json"


try:
    from lab.providers import store as _provider_store

    _provider_store.providers_path = _isolated_providers_path
except Exception:  # pragma: no cover - 只有 lab 装不上时才会走到
    pass
