"""W4-D1：新增配置项的默认值与交叉校验（纯内存，不连库、不联网）。

这里测的是「决策有没有被配置层守住」，不是 pydantic 本身：
- 切片重叠必须小于块长 —— 配错的表现是"任务卡住"或"库里塞满重复切片"，
  和"模型效果不好"很难区分，所以必须在构造 Settings 时就炸；
- embedding 单批上限 10 —— DashScope 的硬限制，写进校验比写在注释里可靠。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from lab.core.config import Settings
from lab.db.models import EMBEDDING_DIM


def _settings(**overrides: object) -> Settings:
    """构造一份只依赖传入参数的 Settings。

    两个刻意的选择：

    - 走 `model_validate(dict)` 而不是直接构造：`BaseSettings` 的 `__init__` 签名用的是
      大写别名（`DATABASE_URL`），直接 `Settings(database_url=...)` 会让 mypy 报 call-arg，
      而 `model_validate` 只校验传进来的 dict，不碰签名。
    - 也因此**不读 .env**：否则同一个测试在开发机和 CI 上跑出两种结果，
      "默认值对不对"就测试不出来了。
    """
    # `"_env_file": None` 是关键：`model_validate` 默认仍会读 `.env`，
    # 于是 `.env` 一改成 EMBEDDING_PROVIDER=local，这里的断言就跟着漂。
    # 显式关掉 env_file 才让「不读 .env」这句承诺真正成立。
    return Settings.model_validate({"_env_file": None, **overrides})


def test_w4_defaults_match_frozen_decisions() -> None:
    settings = _settings()
    # 决策 §D1
    assert settings.chunk_size == 400
    assert settings.chunk_overlap == 60
    # 决策 §D3
    assert settings.embedding_provider == "api"
    assert settings.embedding_model == "text-embedding-v3"
    assert settings.embedding_dim == EMBEDDING_DIM
    assert settings.embedding_batch_size == 10
    # DSN 默认指向宿主机上的 compose postgres（容器里由 compose 覆盖成 postgres:5432）
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert "127.0.0.1:5432" in settings.database_url


def test_embedding_api_key_is_optional() -> None:
    # 解析/切片（D2~D4）不需要 embedding 凭据，只有 D5 真调用时才检查，
    # 否则"只想跑个解析测试"的人也被迫配 key。
    assert _settings().embedding_api_key is None


def test_chunk_overlap_must_be_smaller_than_chunk_size() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _settings(chunk_size=100, chunk_overlap=100)
    assert "CHUNK_OVERLAP" in str(exc_info.value)


def test_chunk_overlap_equal_to_size_is_rejected() -> None:
    # 相等是最坏情况：步进为 0，切片循环永远推不动。
    with pytest.raises(ValidationError):
        _settings(chunk_size=200, chunk_overlap=200)


def test_chunk_overlap_can_be_zero() -> None:
    # 不允许重叠是合法配置（虽然默认不用）：不该被校验误伤。
    assert _settings(chunk_size=200, chunk_overlap=0).chunk_overlap == 0


def test_embedding_batch_size_is_capped_at_ten() -> None:
    # 超过 10 条 DashScope 直接报 InvalidParameter，这里提前拦。
    with pytest.raises(ValidationError):
        _settings(embedding_batch_size=11)


def test_embedding_provider_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        _settings(embedding_provider="openai")


def test_agent_approval_timeout_is_configurable() -> None:
    # 审批等待上限可配：太短会在长任务里误杀，太长会让断线的请求把进程挂住。
    assert _settings().agent_approval_timeout_s == 120.0
    assert _settings(agent_approval_timeout_s=30).agent_approval_timeout_s == 30
    with pytest.raises(ValidationError):
        _settings(agent_approval_timeout_s=0)


def test_agents_md_injection_is_on_by_default() -> None:
    # 默认注入；关掉只为对照排查，不该反过来成为默认。
    assert _settings().agent_agents_md is True
    assert _settings(agent_agents_md=False).agent_agents_md is False
