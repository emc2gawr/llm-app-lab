"""W1-D3 验收：settings + logging + errors 串起来。"""

from __future__ import annotations

from pydantic import ValidationError

from lab.core.config import get_settings
from lab.core.errors import AppError, ConfigError
from lab.core.logging import get_logger, setup_logging


def main() -> None:
    try:
        settings = get_settings()
    except ValidationError as exc:                    # pydantic 的错 → 转成我们的业务异常
        raise ConfigError("配置缺失或非法，请检查 .env", detail=str(exc)) from exc

    setup_logging(settings.log_level)
    log = get_logger("lab.settings_demo")

    log.info("model=%s base_url=%s timeout=%ss",
         settings.llm_model, settings.llm_base_url, settings.timeout_s)
    log.info("api_key=%s", settings.llm_api_key)
    log.debug("这条只有 LOG_LEVEL=DEBUG 才出现")        # 演示级别过滤
    log.warning("这是一条 warning，用于确认级别生效")


if __name__ == "__main__":
    try:
        main()
    except AppError as exc:                            # 统一兜底出口：业务异常都从这里走
        print(f"程序异常退出：{exc}")
        raise SystemExit(1) from exc