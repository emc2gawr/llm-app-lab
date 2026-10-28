"""W1-D3：统一日志。一处 setup，全项目 get_logger；格式统一、级别可配。"""

from __future__ import annotations

import logging


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,          # 覆盖已有 handler，测试/多次调用不叠加
    )


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)