"""解析层的错误。

分层规则和 `lab.core.errors` 一致：所有错误都继承 `AppError`，自带稳定的 `code`，
这样 API 层（D6）能把它们原样映射成 HTTP 状态码和错误体，不需要 `isinstance` 判断。

- `ParseError`：这一份文档解析不了（坏文件、加密、格式不认识……），**可归因到用户输入**；
- 子类只是把 `code` 细分，方便检索调试页按错误类型统计"语料里有多少份是坏的"。
"""

from __future__ import annotations

from lab.core.errors import AppError


class ParseError(AppError):
    """解析失败的总类。HTTP 层应映射成 4xx（文件问题），而不是 5xx。"""

    code = "parse_error"


class UnsupportedFormatError(ParseError):
    """扩展名不在支持列表里。

    单独一个 code 的原因是：这是"我们不做"，不是"文件坏了"，
    调试页要能区分"不支持"和"解析出错"，否则会误判成解析器的 bug。
    """

    code = "unsupported_format"


class EncryptedDocumentError(ParseError):
    """带密码的 PDF。W4 不支持解密。

    为什么不让 PyMuPDF 传空密码试试：有的文档空密码能开（只是"权限口令"），
    有的不行。静默尝试会让人以为"解析成功了，只是内容少"，比直接报错更难查。
    """

    code = "encrypted_document"


class EmptyTextLayerError(ParseError):
    """没有文字层：纯图片扫描件、或者只有图的 PPT。

    它是最常见的"解析成功但没内容"，必须显式失败，否则会往库里塞一堆空切片，
    D5 之后再排查就要逐个文件回看。
    """

    code = "empty_text_layer"


class OcrNotConfiguredError(ParseError):
    """需要 OCR（图片/扫描件），但没有配置 OCR 凭据。

    单独成类是为了让报错可操作：用户看到 `ocr_not_configured` 就知道
    "去 .env 配 OCR_API_KEY"，而不是去猜图片格式解析哪里写错了。
    """

    code = "ocr_not_configured"


class EmbeddingError(AppError):
    """向量化失败的总类（重试用尽、响应畸形、维度不一致……）。

    归到 5xx 一类：这不是用户文件的问题，是"外部服务/我们自己的配置"的问题。
    4xx 的 401（key 错）我们也在实现里直接抛这个 —— 因为它同样是"配置问题"，
    让用户去改 .env，而不是让他怀疑自己上传的文件。
    """

    code = "embedding_error"


class EmbeddingNotConfiguredError(EmbeddingError):
    """没有可用的 embedding 凭据。

    单独一个 code，和 `OcrNotConfiguredError` 同一个道理：报错要能指导动作 ——
    看到 `embedding_not_configured` 就知道"去 .env 配 EMBEDDING_API_KEY，
    或者先用 --embedder hash 跑离线链路"，而不是去翻 embedding 请求的代码。
    """

    code = "embedding_not_configured"


class DocumentTooLargeError(AppError):
    """上传文件超过体积上限。

    用 413 而不是 422：这不是"内容格式不对"，而是"这个请求体我们收不下"；
    客户端看到 413 该做的是分片/换对象存储，而不是改文件格式重试。
    """

    code = "document_too_large"


class RerankError(AppError):
    """重排失败（网络、HTTP 错误、响应畸形）。

    归 502：重排是**可选增强**，失败时调用方该降级用初召回顺序，而不是把
    用户挡在错误页上 —— 所以这个异常在 M3 的链路里会被捕获并降级。
    """

    code = "rerank_error"


class RerankNotConfiguredError(RerankError):
    """没有配置重排凭据：报错要能指导动作（配 RERANK_API_KEY 或关掉 rerank）。"""

    code = "rerank_not_configured"


class IndexParamsMismatchError(AppError):
    """同一份文件已经用另一套切片参数索引过。

    幂等键是文件内容哈希，而它和切片参数无关：换 `chunk_size` 重跑时文件字节没变、
    哈希没变，如果只按哈希判重就会**静默跳过**，库里仍是旧切片 —— 24 组参数实验
    会全部读到同一份数据，而输出看起来完全正常。所以这里显式失败，让调用方自己
    决定是沿用旧参数还是清库重灌（`scripts/index_corpus.py --reset-index`）。

    HTTP 层映射 409：不是"请求格式错"，也不是"服务挂了"，而是与库里状态冲突。
    """

    code = "index_params_mismatch"
