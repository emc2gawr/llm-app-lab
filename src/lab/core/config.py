"""W1-D3：统一配置。环境变量只在这里读一次、校验一次，业务代码不再出现 os.getenv。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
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

    @property
    def effective_read_timeout_s(self) -> float:
        """读超时优先用 READ_TIMEOUT_S，否则回退到旧的 TIMEOUT_S。"""
        return self.read_timeout_s or self.timeout_s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
