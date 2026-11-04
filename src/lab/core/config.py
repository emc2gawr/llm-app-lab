"""W1-D3：统一配置。环境变量只在这里读一次、校验一次，业务代码不再出现 os.getenv。

W4-D1 增补：RAG 数据侧的连接串、embedding 参数、切片参数也在这里冻结。
原则不变——凡是"改一下环境变量就换行为"的东西，必须有一个带校验的字段，
而不是散落在某个模块里的 `os.getenv("CHUNK_SIZE", 400)`。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 锚定项目根：src/lab/core/config.py → parents[3] = 仓库根
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # 注意：alias 必须和 .env 里的变量名一字不差（LLM_*）
    llm_api_key: SecretStr = Field(..., alias="LLM_API_KEY")
    llm_base_url: str = Field("https://api.deepseek.com", alias="LLM_BASE_URL")
    llm_model: str = Field("deepseek-flash", alias="LLM_MODEL")
    # W3-D1：连接超时和读超时分开配置。
    # - connect_timeout_s 控制 TCP/TLS 建连阶段，通常几秒足够；
    # - read_timeout_s 控制等上游第一个字节/下一块数据的时间，长任务需要更大；
    # - timeout_s 是 W1/W2 的旧配置，仍作为 read_timeout_s 未设置时的回退值。
    timeout_s: float = Field(30.0, alias="TIMEOUT_S")  # 旧配置，兼容已有 .env
    connect_timeout_s: float = Field(5.0, gt=0, alias="CONNECT_TIMEOUT_S")
    read_timeout_s: float | None = Field(None, gt=0, alias="READ_TIMEOUT_S")
    # W3-D1：同时在飞的请求上限，避免一次流量高峰把线程/连接池打爆。
    max_concurrency: int = Field(8, ge=1, alias="MAX_CONCURRENCY")
    queue_timeout_s: float = Field(5.0, ge=0, alias="QUEUE_TIMEOUT_S")
    log_level: str = Field("INFO", alias="LOG_LEVEL")  # .env 没有，走默认

    # ------------------------------------------------------------------
    # W4-D1：数据库
    # ------------------------------------------------------------------
    # 两个默认值不是随便写的：
    # - 宿主机跑（alembic / 脚本 / 本地 uvicorn）→ 127.0.0.1:5432；
    # - 容器里跑 → compose.yaml 的 environment 会覆盖成 postgres:5432。
    # 这样同一个 .env 在两种场景下都成立，不需要为容器单独准备一份配置。
    database_url: str = Field(
        "postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm",
        alias="DATABASE_URL",
    )
    redis_url: str = Field("redis://127.0.0.1:6379/0", alias="REDIS_URL")
    # 连接池大小。默认 5+5：Postgres 默认 max_connections=100，
    # 留足余量给 psql / alembic / 未来的多进程 worker。
    db_pool_size: int = Field(5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(5, ge=0, alias="DB_MAX_OVERFLOW")

    # ------------------------------------------------------------------
    # W4-D1：embedding（决策见 docs/decisions-w4.md §D3）
    # ------------------------------------------------------------------
    embedding_provider: Literal["api", "local"] = Field("api", alias="EMBEDDING_PROVIDER")
    embedding_api_base: str = Field(
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="EMBEDDING_API_BASE",
    )
    # 允许为空：解析/切片（D2~D4）完全不需要 embedding 凭据，
    # 只有 D5 真正调用时才检查，否则"只想跑个解析测试"的人也被迫配 key。
    embedding_api_key: SecretStr | None = Field(None, alias="EMBEDDING_API_KEY")
    embedding_model: str = Field("text-embedding-v3", alias="EMBEDDING_MODEL")
    # 必须与 lab.db.models.EMBEDDING_DIM 一致，启动时比对（见 ensure_embedding_dim）。
    embedding_dim: int = Field(1024, ge=1, alias="EMBEDDING_DIM")
    # 上界 10 不是保守估计：DashScope 的 text-embedding-v3 单批最多 10 条 input，
    # 超了直接报 InvalidParameter。把限制写进类型校验，比写在注释里可靠。
    embedding_batch_size: int = Field(10, ge=1, le=10, alias="EMBEDDING_BATCH_SIZE")

    # ------------------------------------------------------------------
    # W4-D1：切片与检索（决策见 docs/decisions-w4.md §D1）
    # ------------------------------------------------------------------
    chunk_size: int = Field(400, ge=1, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(60, ge=0, alias="CHUNK_OVERLAP")
    top_k: int = Field(5, ge=1, le=50, alias="TOP_K")

    @model_validator(mode="after")
    def _validate_chunk_params(self) -> Settings:
        """重叠必须小于块长。

        否则切片要么死循环（步进为 0），要么每块都完全包含在下一块里（永远切不完）。
        这种参数配错在运行时的表现是"任务卡住"或"库里塞进一模一样的切片"，
        很难和"模型效果不好"区分开，所以必须在这里拦住。
        """
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError(
                f"CHUNK_OVERLAP({self.chunk_overlap}) 必须小于 CHUNK_SIZE({self.chunk_size})"
            )
        return self

    @property
    def effective_read_timeout_s(self) -> float:
        """读超时优先用 READ_TIMEOUT_S，否则回退到旧的 TIMEOUT_S。"""
        return self.read_timeout_s or self.timeout_s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
