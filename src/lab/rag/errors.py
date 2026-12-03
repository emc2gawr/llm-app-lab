"""RAG 解析 / 向量化 / 精排错误：各自带稳定 `code`，由 API 层映射成 HTTP 状态码。

`ParseError` 及子类归用户输入（4xx），`EmbeddingError` / `RerankError` 归外部服务或
配置问题（5xx / 502）；子类只是细分 `code`，便于按错误类型统计。
"""

from __future__ import annotations

from lab.core.errors import AppError


class ParseError(AppError):
    """解析失败的总类，HTTP 层映射 4xx（文件问题）。"""

    code = "parse_error"


class UnsupportedFormatError(ParseError):
    """扩展名不在支持列表：是「我们不做」，不是「文件坏了」，须与解析失败区分。"""

    code = "unsupported_format"


class EncryptedDocumentError(ParseError):
    """带密码的 PDF，不支持解密；也不盲目试空密码（会伪装成解析成功，更难查）。"""

    code = "encrypted_document"


class EmptyTextLayerError(ParseError):
    """没有文字层（纯图片扫描件 / 只有图的 PPT）；必须显式失败，否则会入库空切片。"""

    code = "empty_text_layer"


class OcrNotConfiguredError(ParseError):
    """需要 OCR 但没有 OCR 凭据；code 指引「去 .env 配 OCR_API_KEY」。"""

    code = "ocr_not_configured"


class EmbeddingError(AppError):
    """向量化失败（重试用尽 / 响应畸形 / 维度不一致）；归 5xx，401 也抛这个。"""

    code = "embedding_error"


class EmbeddingNotConfiguredError(EmbeddingError):
    """没有可用的 embedding 凭据；code 指向 `.env` 的 EMBEDDING_API_KEY。"""

    code = "embedding_not_configured"


class DocumentTooLargeError(AppError):
    """上传文件超过体积上限；映射 413 而不是 422（是收不下，不是格式错）。"""

    code = "document_too_large"


class RerankError(AppError):
    """重排失败（网络 / HTTP 错误 / 响应畸形）；归 502，调用方应降级用初召回顺序。"""

    code = "rerank_error"


class RerankNotConfiguredError(RerankError):
    """没有配置重排凭据：配 RERANK_API_KEY 或关掉 rerank。"""

    code = "rerank_not_configured"


class EmptyAnswerError(AppError):
    """模型没有返回答案正文（推理模型把额度烧在思考上）；映射 502，不能静默返回空答案。"""

    code = "empty_answer"


class IndexParamsMismatchError(AppError):
    """同一份文件已用另一套切片参数索引过；映射 409（与库里状态冲突）。

    幂等键是文件内容哈希，与切片参数无关：换参数重跑时哈希没变，只按哈希判重会
    静默跳过、库里全是旧切片。所以显式失败，由调用方决定沿用旧参数还是 `--reset-index`。
    """

    code = "index_params_mismatch"
