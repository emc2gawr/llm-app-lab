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
    timeout_s: float = Field(30.0, alias="TIMEOUT_S")     # .env 没有，走默认
    log_level: str = Field("INFO", alias="LOG_LEVEL")     # .env 没有，走默认


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]