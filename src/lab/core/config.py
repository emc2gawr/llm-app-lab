"""统一配置：环境变量只在这里读一次、校验一次，业务代码不再出现 os.getenv。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# `.env` 位置由 `lab.paths.env_file()` 决定（检出用仓库根，安装版用数据目录）。
from lab.paths import app_data_dir
from lab.paths import env_file as _env_file


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # 模型与密钥不在这里，由设置页写进 `data/providers.json`；旧 `.env` 里残留的 `LLM_*`
    # 会被 `extra="ignore"` 静默忽略（`lab doctor` 会提示已不再生效）。
    # connect_timeout_s 控制 TCP/TLS 建连；read_timeout_s 控制等首字节/下一块数据；
    # timeout_s 是旧配置，仅在未设 READ_TIMEOUT_S 时作为回退。
    # 旧配置，只在未设 READ_TIMEOUT_S 时作为读超时回退；本地推理模型一次生成常超过 30s。
    timeout_s: float = Field(120.0, alias="TIMEOUT_S")
    connect_timeout_s: float = Field(5.0, gt=0, alias="CONNECT_TIMEOUT_S")
    read_timeout_s: float | None = Field(None, gt=0, alias="READ_TIMEOUT_S")
    # 同时在飞的请求上限，避免流量高峰打爆线程/连接池。
    max_concurrency: int = Field(8, ge=1, alias="MAX_CONCURRENCY")
    queue_timeout_s: float = Field(5.0, ge=0, alias="QUEUE_TIMEOUT_S")
    log_level: str = Field("INFO", alias="LOG_LEVEL")  # .env 没有，走默认

    # 审批卡片等人点的上限：太短会在长任务里误杀，太长会让断线的请求把进程挂住。
    agent_approval_timeout_s: float = Field(120.0, gt=0, alias="AGENT_APPROVAL_TIMEOUT_S")
    # 请求预算的上下文窗口（M②）：prompt+回复超了在本地 400，不去撞上游。
    model_context_tokens: int = Field(256_000, gt=0, alias="MODEL_CONTEXT_TOKENS")
    # 是否把工作目录的 AGENTS.md 注入 system 提示（默认开；关掉便于对照排查）。
    agent_agents_md: bool = Field(True, alias="AGENT_AGENTS_MD")
    # MCP 只读工具超过这个数就改走「检索 + 调用」，避免每轮 prompt 塞上百个 schema。
    mcp_tool_catalog_limit: int = Field(64, gt=0, alias="MCP_TOOL_CATALOG_LIMIT")
    #: 进程内定时调度：关掉只留 REST 管理，不起扫描循环。
    scheduler_enabled: bool = Field(True, alias="SCHEDULER_ENABLED")
    scheduler_tick_s: float = Field(5.0, gt=0, alias="SCHEDULER_TICK_S")

    # 三个本地 sqlite 的历史保留天数：0 = 不清理。默认值保持改动前的行为
    # （用量/余额原为 30 天，审计此前不清理）。
    usage_retention_days: int = Field(30, ge=0, alias="USAGE_RETENTION_DAYS")
    balance_retention_days: int = Field(30, ge=0, alias="BALANCE_RETENTION_DAYS")
    audit_retention_days: int = Field(0, ge=0, alias="AUDIT_RETENTION_DAYS")

    # 默认给宿主机（127.0.0.1:5432）；容器里由 compose.yaml 的 environment 覆盖成 postgres:5432。
    database_url: str = Field(
        "postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm",
        alias="DATABASE_URL",
    )
    redis_url: str = Field("redis://127.0.0.1:6379/0", alias="REDIS_URL")
    # 默认 5+5：Postgres 默认 max_connections=100，留余量给 psql / alembic / 多进程 worker。
    db_pool_size: int = Field(5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(5, ge=0, alias="DB_MAX_OVERFLOW")

    #: `hash` 是离线确定性实现，只用于冒烟/联调（向量无语义，不能评估检索质量）；
    #: `local` 走 LM Studio / 任意 OpenAI 兼容服务。
    embedding_provider: Literal["api", "local", "hash"] = Field("api", alias="EMBEDDING_PROVIDER")
    embedding_api_base: str = Field(
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="EMBEDDING_API_BASE",
    )
    # 允许为空：解析/切片不需要 embedding 凭据，只有真正调用时才检查。
    embedding_api_key: SecretStr | None = Field(None, alias="EMBEDDING_API_KEY")
    embedding_model: str = Field("text-embedding-v3", alias="EMBEDDING_MODEL")
    # 必须与 lab.db.models.EMBEDDING_DIM 一致，启动时比对（见 ensure_embedding_dim）。
    embedding_dim: int = Field(1024, ge=1, alias="EMBEDDING_DIM")
    # 上界 10 是 DashScope text-embedding-v3 的单批 input 上限，超了报 InvalidParameter。
    embedding_batch_size: int = Field(10, ge=1, le=10, alias="EMBEDDING_BATCH_SIZE")

    # 本地推理服务（LM Studio / vLLM / TEI，OpenAI 兼容）。
    # WSL2 mirrored 网络下，宿主机的 1234 端口在 WSL 里就是 127.0.0.1:1234。
    local_base_url: str = Field("http://127.0.0.1:1234/v1", alias="LOCAL_BASE_URL")
    # 必须是 1024 维才能接上现有 vector(1024) 表结构与 HNSW 索引；
    # 换维度要新增迁移 + 重灌全部向量。
    local_embedding_model: str = Field(
        "text-embedding-qwen3-embedding-0.6b", alias="LOCAL_EMBEDDING_MODEL"
    )
    # 本地没有 DashScope 的 10 条硬上限；实测 batch 8/16 吞吐相同。
    local_embedding_batch_size: int = Field(16, ge=1, le=128, alias="LOCAL_EMBEDDING_BATCH_SIZE")
    # reranker 用 4b：0.6b 在细粒度判别上明显更差。
    local_rerank_model: str = Field("qwen.qwen3-reranker-4b", alias="LOCAL_RERANK_MODEL")

    chunk_size: int = Field(400, ge=1, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(60, ge=0, alias="CHUNK_OVERLAP")
    top_k: int = Field(5, ge=1, le=50, alias="TOP_K")
    # 问答只保留分数最高的几篇文档、几段切片：跨文档噪声会让模型拒答或把不相干段落拼在一起。
    rag_focus_docs: int = Field(2, ge=1, le=5, alias="RAG_FOCUS_DOCS")
    rag_focus_chunks: int = Field(6, ge=1, le=20, alias="RAG_FOCUS_CHUNKS")

    # "none" 明确关掉 OCR：遇到图片件报 ocr_not_configured，而不是静默返回空文本。
    ocr_provider: Literal["api", "none"] = Field("api", alias="OCR_PROVIDER")
    ocr_api_base: str = Field(
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="OCR_API_BASE",
    )
    # 留空时回退到 EMBEDDING_API_KEY（同一个 DashScope 账号）。
    ocr_api_key: SecretStr | None = Field(None, alias="OCR_API_KEY")
    ocr_model: str = Field("qwen-vl-ocr-latest", alias="OCR_MODEL")
    # 视觉 OCR 整图推理，比文本 embedding 慢，默认 60s。
    ocr_timeout_s: float = Field(60.0, gt=0, alias="OCR_TIMEOUT_S")
    # 图片 base64 进请求体膨胀约 1/3：10MB 原图 ≈ 13.3MB，接近多数网关上限。
    ocr_max_bytes: int = Field(10 * 1024 * 1024, gt=0, alias="OCR_MAX_BYTES")

    # DashScope 的重排端点不是 OpenAI 兼容格式，base 到 /api/v1/services/rerank 为止。
    rerank_api_base: str = Field(
        "https://dashscope.aliyuncs.com/api/v1/services/rerank", alias="RERANK_API_BASE"
    )
    #: `api` = DashScope `qwen3-rerank`；`local` = LM Studio 的 `qwen3-reranker`
    #: （走 chat + logprobs 打分，本地没有 /v1/rerank 端点）。
    rerank_provider: Literal["api", "local"] = Field("api", alias="RERANK_PROVIDER")
    # 留空则回退到 EMBEDDING_API_KEY（同一个 DashScope key）。
    rerank_api_key: SecretStr | None = Field(None, alias="RERANK_API_KEY")
    # qwen3-rerank 是当前在售模型；gte-rerank 系列 2026-05-30 下线。
    rerank_model: str = Field("qwen3-rerank", alias="RERANK_MODEL")
    rerank_timeout_s: float = Field(30.0, gt=0, alias="RERANK_TIMEOUT_S")
    # 初召回多少条进重排：课程建议 20，也是多花一次 API 调用的合理上限。
    rerank_candidates: int = Field(20, ge=1, le=100, alias="RERANK_CANDIDATES")
    # 关掉就不调重排服务（离线/冒烟环境），响应里 rerank.applied 为 false。
    rerank_enabled: bool = Field(True, alias="RERANK_ENABLED")

    # 温度 0：任务是「照着资料复述 + 标注来源」，采样创意都是幻觉来源。
    answer_temperature: float = Field(0.0, ge=0.0, le=2.0, alias="ANSWER_TEMPERATURE")
    # 上限 800：够写 5 条引用段落，又能截断「继续胡说的冲动」。
    answer_max_tokens: int = Field(800, ge=1, alias="ANSWER_MAX_TOKENS")
    # 拒答阈值：最相关片段的余弦距离超过它就拒答、不调模型。
    # 实测真实向量命中距离在 0.31~0.51，0.55 留了一点余量。
    answer_distance_threshold: float = Field(
        0.55, ge=0.0, le=2.0, alias="ANSWER_DISTANCE_THRESHOLD"
    )

    # 带几轮历史进 prompt：3 轮是「够用且不挤占资料」的经验值；0 等于关掉多轮。
    conversation_history_turns: int = Field(3, ge=0, le=10, alias="CONVERSATION_HISTORY_TURNS")
    # 改写总开关：关掉后「那第二点呢」会原样进检索（对照实验用）。
    rewrite_enabled: bool = Field(True, alias="REWRITE_ENABLED")
    # 改写输出很短，120 已足够；给多了模型容易开始解释改写理由。
    rewrite_max_tokens: int = Field(120, ge=1, alias="REWRITE_MAX_TOKENS")

    # 网页搜索走本机 SearXNG：留空即关闭（对话开关置灰、任务模式不注册网页工具）。
    web_search_base_url: str = Field("", alias="WEB_SEARCH_BASE_URL")
    # 对话模式一次搜几条：8 条够模型挑，又不至于把 prompt 塞满。
    web_search_limit: int = Field(8, ge=1, le=20, alias="WEB_SEARCH_LIMIT")
    web_search_language: str = Field("zh-CN", alias="WEB_SEARCH_LANGUAGE")
    web_search_timeout_s: float = Field(10.0, gt=0, alias="WEB_SEARCH_TIMEOUT_S")
    web_fetch_timeout_s: float = Field(20.0, gt=0, alias="WEB_FETCH_TIMEOUT_S")
    # 抓取上限：响应最多收 2MB，正文最多 2 万字符，超了截断并标注。
    web_fetch_max_bytes: int = Field(2_000_000, ge=1024, alias="WEB_FETCH_MAX_BYTES")
    web_fetch_max_chars: int = Field(20_000, ge=1000, alias="WEB_FETCH_MAX_CHARS")
    # 打开对话开关后先让模型判断要不要联网；关掉则回到「开了必搜」。
    web_search_decide: bool = Field(True, alias="WEB_SEARCH_DECIDE")
    # 对话模式最多联网几轮（模型可以连着搜/读几次再回答）：4 轮够「搜 → 读 → 再搜」。
    web_search_max_steps: int = Field(10, ge=1, le=10, alias="WEB_SEARCH_MAX_STEPS")
    # 一轮里最多读几个链接：摘要不够时由模型自己挑；2 个够交叉验证，再多响应会拖长。
    web_search_max_fetches: int = Field(2, ge=0, le=5, alias="WEB_SEARCH_MAX_FETCHES")

    # 留空 = 完全不校验；填了就必须带 X-API-Token。
    # 用 SecretStr：不会出现在 repr / 日志 / 报错信息里。
    api_token: SecretStr | None = Field(None, alias="API_TOKEN")
    # 前端构建产物目录，容器里由 Dockerfile 的 ENV WEB_DIST 指定。
    # 必须能由环境变量覆盖：`Path(__file__).parents[3]` 只在 editable 安装下指向仓库根，
    # 容器里装进 site-packages 后会变成 /app/.venv/lib/python3.12，静态目录就找不到。
    web_dist: Path | None = Field(None, alias="WEB_DIST")
    # 控制台构建产物目录（ENV CONSOLE_DIST）。单独一个字段：两个前端产物目录不同，
    # 也可能只装其中一个。
    console_dist: Path | None = Field(None, alias="CONSOLE_DIST")

    # 运行期数据目录的可见/校验入口：真实路径由 `lab.paths.app_data_dir()` 决定，
    # 它只认真实环境变量。写进 `.env` 会与 `app_data_dir()` 不一致，由下面
    # `_check_lab_data_dir_agrees` 变成启动期报错（静默偏掉最难查）。
    lab_data_dir: Path | None = Field(None, alias="LAB_DATA_DIR")

    @property
    def web_search_configured(self) -> bool:
        """SearXNG 地址非空才算配置好。"""
        return bool(self.web_search_base_url.strip())

    @field_validator(
        "embedding_api_key",
        "ocr_api_key",
        "rerank_api_key",
        "api_token",
        "web_dist",
        "console_dist",
        "lab_data_dir",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        """`.env` 里写 `X=` 时 pydantic 给的是空字符串而不是 None。

        空 SecretStr 会让「留空回退到 EMBEDDING_API_KEY」失效；空串 Path 会变成 `Path(".")`，
        于是「没配」被当成「配了」（WEB_DIST 挂到 cwd、数据目录跟着工作目录漂）。
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_chunk_params(self) -> Settings:
        """重叠必须小于块长：否则切片步进为 0（死循环）或每块被下一块完全包含。"""
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError(
                f"CHUNK_OVERLAP({self.chunk_overlap}) 必须小于 CHUNK_SIZE({self.chunk_size})"
            )
        return self

    @model_validator(mode="after")
    def _check_lab_data_dir_agrees(self) -> Settings:
        """`LAB_DATA_DIR` 只作为真实环境变量生效；写进 `.env` 会在这里启动即报错。

        静默不一致的表现是「配置文件里写了新目录，数据还是落在老地方」，看起来完全正常。
        """
        if self.lab_data_dir is None:
            return self

        # 两边都 expanduser 后再比：用户写 `~/x` 时两边都要展开才对得上。
        declared = self.lab_data_dir.expanduser()
        effective = app_data_dir()
        if declared != effective:
            raise ValueError(
                f"LAB_DATA_DIR={declared} 没有生效（当前实际数据目录是 {effective}）。"
                "LAB_DATA_DIR 必须作为**真实环境变量**设置，写进 .env 不生效："
                "改成 `LAB_DATA_DIR=... uv run llm-cli ...` 或在 shell 里 export。"
            )
        return self

    @property
    def effective_read_timeout_s(self) -> float:
        """读超时优先用 READ_TIMEOUT_S，否则回退到旧的 TIMEOUT_S。"""
        return self.read_timeout_s or self.timeout_s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
