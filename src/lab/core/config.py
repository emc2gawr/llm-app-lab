"""W1-D3：统一配置。环境变量只在这里读一次、校验一次，业务代码不再出现 os.getenv。

W4-D1 增补：RAG 数据侧的连接串、embedding 参数、切片参数也在这里冻结。
原则不变——凡是"改一下环境变量就换行为"的东西，必须有一个带校验的字段，
而不是散落在某个模块里的 `os.getenv("CHUNK_SIZE", 400)`。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# `.env` 的位置由 `lab.paths.env_file()` 决定（检出用仓库根，安装版用数据目录）。
# 别名成 `_env_file` 是为了和下面 `SettingsConfigDict` 的关键字参数区分开。
from lab.paths import app_data_dir
from lab.paths import env_file as _env_file


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # W12：模型与密钥**不在这里**了。它们由设置页写进 `data/providers.json`，
    # 换一家第三方中转站不用改文件、不用重启进程。`.env` 只留「跑起来要用的
    # 基础设施」（数据库、切片、embedding、OCR…）。
    #
    # 老版本 `.env` 里残留的 `LLM_*` 会被下面的 `extra="ignore"` 静默忽略，
    # 所以 `lab doctor` 会主动提示一句「已不再生效」，免得有人以为 key 还在用。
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
    # W12-B3：三个本地 sqlite 的历史保留天数
    # ------------------------------------------------------------------
    # 0 = 不清理。三个默认值都保持「改动前的行为」：用量/余额原来写死 30 天，
    # 审计此前根本没有清理逻辑，所以审计的 0 不是「懒得定」，而是「不顺手改变现状」。
    # 想要别的保留期就显式给天数，下次写入时按新值清。
    usage_retention_days: int = Field(30, ge=0, alias="USAGE_RETENTION_DAYS")
    balance_retention_days: int = Field(30, ge=0, alias="BALANCE_RETENTION_DAYS")
    audit_retention_days: int = Field(0, ge=0, alias="AUDIT_RETENTION_DAYS")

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

    #: `hash` 是离线确定性实现（无 key 也能跑通"入库 + 检索"），
    #: 只用于冒烟/联调；它产出的向量没有语义，不能用来评估检索质量。
    #: `local` 走 LM Studio / 任意 OpenAI 兼容服务（见 `lab.rag.embedding.local`）。
    embedding_provider: Literal["api", "local", "hash"] = Field("api", alias="EMBEDDING_PROVIDER")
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

    # --- W6-D5：本地推理服务（LM Studio / vLLM / TEI，OpenAI 兼容） ---
    # 为什么要有：W6 评测周 DashScope 欠费，重灌索引与跑基线全部阻塞。
    # 本地服务让评测不依赖付费账号 —— "评测要能反复跑"的前提。
    # WSL2 mirrored 网络模式下，宿主机的 1234 端口在 WSL 里就是 127.0.0.1:1234。
    local_base_url: str = Field("http://127.0.0.1:1234/v1", alias="LOCAL_BASE_URL")
    # 必须是 1024 维才能接上现有的 `vector(1024)` 表结构与 HNSW 索引；
    # 换维度要新增迁移 + 重灌全部向量（见 lab.rag.embedding.local 的维度校验）。
    local_embedding_model: str = Field(
        "text-embedding-qwen3-embedding-0.6b", alias="LOCAL_EMBEDDING_MODEL"
    )
    # 本地没有 DashScope 的 10 条硬上限；实测 batch 8/16 吞吐相同（12 ms/条）。
    local_embedding_batch_size: int = Field(16, ge=1, le=128, alias="LOCAL_EMBEDDING_BATCH_SIZE")
    # reranker 用 4b：0.6b 在"同一批同源文档、只有年份不同"的细粒度判别上
    # 只赢 2/4，4b 关掉 reasoning 后赢 4/5（实测见 _w6_stage/data/rerank_4b_probe.txt）。
    local_rerank_model: str = Field("qwen.qwen3-reranker-4b", alias="LOCAL_RERANK_MODEL")

    chunk_size: int = Field(400, ge=1, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(60, ge=0, alias="CHUNK_OVERLAP")
    top_k: int = Field(5, ge=1, le=50, alias="TOP_K")

    # "api" = DashScope 的 qwen-vl-ocr（OpenAI 兼容接口）；"none" = 明确关掉，
    # 遇到图片件报 ocr_not_configured，而不是静默返回空文本。
    ocr_provider: Literal["api", "none"] = Field("api", alias="OCR_PROVIDER")
    ocr_api_base: str = Field(
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="OCR_API_BASE",
    )
    # 留空时回退到 EMBEDDING_API_KEY：同一个 DashScope 账号，多数人只需要配一个 key。
    ocr_api_key: SecretStr | None = Field(None, alias="OCR_API_KEY")
    ocr_model: str = Field("qwen-vl-ocr-latest", alias="OCR_MODEL")
    # 视觉 OCR 比文本 embedding 慢得多（整图推理），默认 60s 而不是 30s。
    ocr_timeout_s: float = Field(60.0, gt=0, alias="OCR_TIMEOUT_S")
    # 请求体里图片是 base64，膨胀约 1/3；10MB 原图 ≈ 13.3MB 请求体，接近多数网关上限。
    # 请求体里图片是 base64，膨胀约 1/3；10MB 原图 ≈ 13.3MB 请求体，接近多数网关上限。
    ocr_max_bytes: int = Field(10 * 1024 * 1024, gt=0, alias="OCR_MAX_BYTES")

    # --- W5：重排（rerank） ---
    # DashScope 的重排端点不是 OpenAI 兼容格式，base 到 /api/v1/services/rerank 为止。
    rerank_api_base: str = Field(
        "https://dashscope.aliyuncs.com/api/v1/services/rerank", alias="RERANK_API_BASE"
    )
    #: `api` = DashScope `qwen3-rerank`；`local` = LM Studio 的 `qwen3-reranker`
    #: （走 chat + logprobs 打分，因为本地没有 /v1/rerank 端点）。
    rerank_provider: Literal["api", "local"] = Field("api", alias="RERANK_PROVIDER")
    # 留空则回退到 EMBEDDING_API_KEY（同一个 DashScope key 两种能力都能用）。
    rerank_api_key: SecretStr | None = Field(None, alias="RERANK_API_KEY")
    # qwen3-rerank 是当前在售模型；gte-rerank 系列 2026-05-30 下线（见 decisions-w5 D3）。
    rerank_model: str = Field("qwen3-rerank", alias="RERANK_MODEL")
    rerank_timeout_s: float = Field(30.0, gt=0, alias="RERANK_TIMEOUT_S")
    # 初召回多少条进重排：课程建议 20，也是"多花一次 API 调用"的合理上限。
    rerank_candidates: int = Field(20, ge=1, le=100, alias="RERANK_CANDIDATES")
    # 关掉就不调重排服务（离线 / 冒烟环境用），响应里 rerank.applied 为 false。
    rerank_enabled: bool = Field(True, alias="RERANK_ENABLED")

    # --- W5：生成（answer） ---
    # 温度 0：这不是写作任务，是要"照着资料复述 + 标注来源"，采样创意都是幻觉来源。
    answer_temperature: float = Field(0.0, ge=0.0, le=2.0, alias="ANSWER_TEMPERATURE")
    # 上限 800：够写 5 条引用段落，又能把"继续胡说的冲动"截断。
    answer_max_tokens: int = Field(800, ge=1, alias="ANSWER_MAX_TOKENS")
    # 拒答阈值：最相关片段的余弦距离超过它就拒答、不调模型。
    # W5 实测真实向量命中距离在 0.31~0.51，0.55 留了一点余量（见 decisions-w5 D4）。
    answer_distance_threshold: float = Field(
        0.55, ge=0.0, le=2.0, alias="ANSWER_DISTANCE_THRESHOLD"
    )

    # --- W5-D5：多轮与查询改写 ---
    # 带几轮历史进 prompt。3 轮是"够用且不挤占资料"的经验值；0 等于关掉多轮。
    conversation_history_turns: int = Field(3, ge=0, le=10, alias="CONVERSATION_HISTORY_TURNS")
    # 改写的总开关：关掉后「那第二点呢」会原样进检索（用于对照实验）。
    rewrite_enabled: bool = Field(True, alias="REWRITE_ENABLED")
    # 改写输出很短，120 已足够；给多了模型容易开始"解释为什么这么改"。
    rewrite_max_tokens: int = Field(120, ge=1, alias="REWRITE_MAX_TOKENS")

    # --- W6.5：Web UI 与可选鉴权 ---
    # 留空 = 完全不校验（现有行为零变化）；填了就必须带 X-API-Token。
    # 用 SecretStr 而不是 str：这样它不会出现在 repr / 日志 / 报错信息里。
    api_token: SecretStr | None = Field(None, alias="API_TOKEN")
    # 前端构建产物目录。容器里由 Dockerfile 的 ENV WEB_DIST=/app/web/dist 指定；
    # 本地默认回退到仓库根的 web/dist（见 main.py 的 create_app）。
    # 为什么必须能由环境变量覆盖：`Path(__file__).parents[3]` 只在 editable 安装下
    # 指向仓库根。容器里 `uv sync --no-editable` 把包装进 site-packages，
    # parents[3] 会变成 /app/.venv/lib/python3.12，静态目录就找不到。
    web_dist: Path | None = Field(None, alias="WEB_DIST")
    # 控制台（网关管理台）的构建产物目录。容器里由 ENV CONSOLE_DIST 指定；
    # 回退链和 `web_dist` 完全同款（见 main.py 的 create_app）。单独一个字段
    # 而不是塞进 web_dist：两个前端的产物目录不同，也可能只装其中一个。
    console_dist: Path | None = Field(None, alias="CONSOLE_DIST")

    # 运行期数据目录（W8-A1）。真正决定路径的是 `lab.paths.app_data_dir()`，
    # 这里只做「可见 + 校验」：`lab doctor` 要能把它打出来，用户也要能在一个
    # 地方看到当前生效的值。
    #
    # **为什么不能只在 `.env` 里写**：`paths` 模块被本模块导入（要拿 `env_file()`），
    # 反向依赖会成环，所以 `app_data_dir()` 只认真实环境变量。写在 `.env` 里的
    # 值只会进到这个字段、不影响实际路径 —— 那是最难查的一类故障，所以下面
    # `_check_lab_data_dir_agrees` 直接把它变成启动期报错，而不是让它沉默地偏掉。
    lab_data_dir: Path | None = Field(None, alias="LAB_DATA_DIR")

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

        对 `SecretStr` 字段：空 SecretStr 是"真值"，会让"留空就回退到
        `EMBEDDING_API_KEY`"的逻辑失效、变成拿空 Bearer 去请求（401）。

        对 `Path | None` 字段：**空字符串会被转成 `Path(".")`**，也就是当前工作目录。
        这个坑比空字符串隐蔽得多——`WEB_DIST=` 会让 `web_dist.is_dir()` 返回 True
        （cwd 当然存在），于是「没配」被当成「配了」，`/app/` 挂到了 cwd 上；
        `LAB_DATA_DIR=` 会把数据目录变成"用户当时在哪个目录就写哪"。
        在入口处统一归一成 None，比在每个调用点判断便宜。
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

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

    @model_validator(mode="after")
    def _check_lab_data_dir_agrees(self) -> Settings:
        """`LAB_DATA_DIR` 只作为真实环境变量生效；写进 `.env` 会在这里炸掉。

        这条校验的存在理由：`Settings` 会从 `.env` 读到 `LAB_DATA_DIR`，但
        `app_data_dir()` 看不见 `.env`（`paths` 不能反向依赖本模块）。两者不一致时
        表现是「配置文件里明明写了新目录，数据还是落在老地方」—— 静默失效，
        而且看起来完全正常。宁可启动就报错，也不要让用户去猜。
        """
        if self.lab_data_dir is None:
            return self

        # 两边都 expanduser 之后再比：一边是本字段（pydantic 原样存进来），
        # 一边是 `app_data_dir()` 的返回值，用户写 `~/x` 时两边都要展开才对得上。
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
