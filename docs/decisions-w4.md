# W4 决策冻结（M0）

> 写这份文档的目的：把「切片多长 / 用什么模型 / 存哪 / 索引怎么建」这些**一旦灌完数据就极难改**的选择，在写第一行 D1 代码之前定死并留下理由。
> 之后任何人（包括三周后的我）想改，必须在这份文件里加一条「翻案记录」，而不是在代码里默默改。
>
> 冻结时间：2026-11-03（W4-D1 开工前）
> 对应课程：`02-12周学习路径与方法.md:230`（W4）、`03-...` 的 RAG 验收标准

---

## 0. 环境基线（实测，不是抄文档）

| 项 | 实测值 | 说明 |
| --- | --- | --- |
| Ubuntu | 26.04.1 LTS (resolute) | 比交接文档写的 24.04 新，系统 `python3` 已是 3.14 |
| Python（项目） | 3.12.15（uv 托管） | `.python-version`=3.12，不受系统 python 影响 |
| Docker | server 29.8.0 / Compose v5.5.1 | 宿主机上的 dify 占了 80/443/5003，但没占 5432/6379/8000 |
| pgvector 镜像 | `pgvector/pgvector:pg16` 已在本地 | 621MB；`vector` 扩展默认可用 |
| GPU | RTX 4070 Ti SUPER（WSL 内可见） | 本地 bge-m3 本来跑得动，但本项目选 API（见 §3） |

结论：**不需要装系统 PostgreSQL**。D1 的数据库就是 compose 里那个 postgres 服务，`docker compose up -d postgres` 一条命令。

---

## D1 切片参数：`chunk_size=400 token / overlap=60 token`

**决策**：默认 400 / 60（15% 重叠），走 Settings，可改。

**理由**
- 400 token ≈ 中文 250~300 字。RAG 的经典甜区是 256~512 token：再小，一个完整论证被切碎，检索命中但答非所问；再大，一个切片里混进多个主题，向量被"平均化"，检索精度掉。
- 15% 重叠是为了**不切断跨句的指代**（"它的第二个问题是……"）。重叠不能太大，否则相邻切片高度相似，top-k 里塞满同一段内容的副本，等于变相降低召回多样性。
- 用 **token** 而不是字符计长度：embedding 模型和 LLM 都按 token 计费/计窗口，用字符数等于把两套账分开记，迟早对不上。

**代价**
- 中文 token 数要真算（D4 会用 `tiktoken` 或模型的 tokenizer 近似），比 `len(text)` 麻烦。
- 400 这个值对**表格/代码块**是错的（见 §2 长表格独立成块）。

**什么时候翻案**：跑 D6 的检索评估集（≥20 条 query）后，若 recall@5 < 0.8，先调 400→256/512 各测一轮，用数字决定，不靠感觉。

---

## D2 切分策略：标题驱动优先，语义边界兜底，重叠只在句末

**决策**：三级优先级 —— ① 按文档标题层级切（`#`/`##`、Word 的 Heading 样式、PPT 的单页）② 超长章节再按段落/句子边界切 ③ 仍超长才硬切，且硬切点向前找最近的句号/换行。**表格整体独立成块，不参与切分。**

**理由**
- 标题是作者给的"语义边界"，比任何算法都准，而且便宜。
- 表格被切开就彻底废了：表头和数据行分离后，一个切片里只剩裸数字，检索和生成都用不了。所以表格单独成块，并把表头复制到每个表格块里。
- 重叠只在句末生效，避免在同一句话中间产生两个半句。

**代价**：解析器（D2/D3）必须把"标题层级"和"表格"这两类结构信息保留下来，不能只吐纯文本 —— 这直接决定了 D2 不能用"PDF 转 txt"那种偷懒做法。

---

## D3 Embedding 模型：通义 `text-embedding-v3`，1024 维，API 调用

**决策**：`EMBEDDING_PROVIDER=api`，模型 `text-embedding-v3`，维度 **1024**，`EMBEDDING_BATCH_SIZE=10`。

**理由**
- 本机有 4070 Ti SUPER，本地 bge-m3 技术上可行，但要吃 2.3GB 权重 + 每次冷启动加载，而且 W4 的重点是"数据管道"，不是"部署模型服务"。用 API 把这块不可控因素拿掉。
- 中文语料上 `text-embedding-v3` 的效果稳定，且和已接入的 LLM 走同一家（同一套 key、同一套网络出口、同一套账单）。
- 1024 维是 v3 的默认输出维度（可选 512/768/1024），选最大是为了精度；代价是 `chunks` 表的向量体积是 1024×4B = 4KB/块。

**代价 / 已知限制**
- **外部依赖**：断网 = D5 完全不能跑。所以 D5 必须有"失败重试 + 断点续传"（已写进 D5 任务）。
- **钱**：按 token 计费，第一次全量灌库有成本（D5 会记录实际数字）。
- **单批上限 10 条**：`text-embedding-v3` 一批最多 10 条 input，超了报 `InvalidParameter`。这个数字**写死在 Settings 的校验里**（`le=10`），而不是靠注释提醒。

**为什么不是"先本地后 API"两条腿**：两套模型的向量**空间不同，不能混用**。混用等于同时维护两份索引。所以只能二选一，选定了就锁定。配置里保留了 `EMBEDDING_PROVIDER` 这个开关位，但 W4 **只实现 `api`**，选 `local` 会明确报错，而不是静默走错路径。

---

## D4 向量索引：HNSW，`m=16 / ef_construction=64`，余弦距离

**决策**：`CREATE INDEX ... USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)`，查询用 `<=>`（cosine distance）。

**理由**
- **不用 ivfflat**：ivfflat 必须先有数据再建索引（`lists` 依赖数据量，且要 `ANALYZE` 才有好效果），而我们的管道是"边灌边查"。HNSW 支持增量插入，灌数据过程中就能查，也不会因为 `lists` 估错而全表扫。
- **余弦而非 L2**：文本 embedding 通常已归一化，余弦是社区默认；`text-embedding-v3` 输出可直接算余弦。
- **`m=16 / ef_construction=64`** 是 pgvector README 的默认值，在"召回 vs 建索引时间 vs 内存"之间平衡。**不调**：W4 数据量在万级，调参收益小于调参成本。

**代价**
- HNSW 建索引慢、吃内存（`m` 越大内存越多）。所以 D5 的**批量灌库时先不建索引**，灌完再建 —— 这条写进 D5 的验收。
- HNSW 是近似检索，`ef_search` 太小会漏。D6 查询时把 `hnsw.ef_search` 设为 100（默认 40）。

**为保证"过滤后仍准确"**：W4 只有单一过滤维度（`doc_id`），且量小，先用"多查几倍再 Python 过滤"。真正的 filtered HNSW（pgvector 0.8 的 `hnsw.iterative_scan`）留给 W5，并在这里标注：**这是 W4 已知的精度妥协**。

---

## D5 表结构：四张表，`chunks.page` 设成 NOT NULL

**决策**
- `documents`：文件级元数据（`filename`/`doc_type`/`content_hash`/`page_count`/`status`/`error`/`meta`）。
- `chunks`：切片级数据（`doc_id`/`chunk_index`/`content`/`token_count`/`content_hash`/`page`/`section`/`embedding`/`meta`）。
- `conversations`：W5 多轮问答的占位表，W4 **只建不写**。
- `usage_events`：W3 的记账落点（W3 只写日志，这里补表）。**这是 W3 欠的账，挂在 D1 一起做**，否则 W5 做成本看板时还要改一次表结构。

**关键一刀：`chunks.page` 是 `NOT NULL`。**
- 这是把课程要求里的"元数据完整到页码"**变成数据库约束**。D2/D3 只要有一处忘了传页码，插入直接失败，不可能"悄悄丢了页码然后在 D6 发现引用不到页"。
- 代价：没有页码概念的格式（比如以后的纯 txt）必须先想清楚给什么值（W4 里 `.txt`/`.md` 语义上是第 1 页），不能留空。

**`embedding` 允许 NULL**：让"解析入库"和"向量化"两个阶段解耦，D5 挂掉可以续跑，不用重解析。

---

## D6 存储边界：向量进库、原文件进磁盘、语料不进 git

**决策**
- 向量 + 切片文本 + 元数据 → PostgreSQL。
- 原始文件 → `E:\learn\_corpus\`（WSL 侧 `/mnt/e/learn/_corpus/`），**不进 git**，也不进数据库（大对象会让备份/迁移变灾难）。
- 测试用的小样本文件 → `tests/fixtures/docs/`，进 git，**每个 < 100KB**。
- 上传接口收的文件 → `data/uploads/`（`.gitignore` 掉）。

**理由**：数据库只存"能重建索引的东西 + 不可重建的元数据"。原文件放磁盘，路径入库；这样换 embedding 模型时只需重灌向量，不必重新上传。

---

## D7 语料来源与合规

**决策**：公开来源，优先 **arXiv 论文**（PDF，自带标题层级和页码，且许可清晰）+ **公开中文技术文档 / 国家标准公开版**（Word）+ **公开 PPT**。来源和许可统一记在 `E:\learn\_corpus\SOURCES.md`（仓库外）。

**理由**：arXiv 的 PDF 结构最规整，最适合验证"页码溯源"这条验收；中文 Word/PPT 补足真实世界的脏数据。只用明确允许再分发的材料，避免把版权内容提交进 git 或上传到任何服务。

---

## D8 契约：W4 明确不做

| 不做 | 归属 | 备注 |
| --- | --- | --- |
| BM25 / 混合检索 / RRF | W5 | 所以 `GET /v1/search` 的返回结构要留出 `score_type` 字段位 |
| rerank | W5 | |
| 引用溯源成品（高亮原文 + 句子级对齐） | W5 | W4 只保证"能定位到 doc+page+chunk" |
| 多轮问答 / 生成侧 | W5 | `conversations` 只建表 |
| 流式 + token 记账 | W5 | `usage_events` 先建表 |
| `/admin/*` 鉴权 | M5 | |
| 100 QPS 压测 | M5 | |

---

## D9 迁移策略：迁移在宿主跑，不在容器里跑

**决策**：`alembic/` 不进 Dockerfile（镜像只 COPY `pyproject.toml`/`uv.lock`/`README.md`/`src`），迁移由开发机执行：`uv run alembic upgrade head`。

**理由**
- 让"改 schema"成为一个**显式的、有人负责的动作**，而不是"容器一重启表就变了"。生产环境里自动迁移是事故高发区。
- 镜像里带 alembic 等于把迁移工具和运行时代码绑死，回滚时没法用旧镜像配新 schema。

**代价**：部署多一步。W5 如果要上线，用 compose 的 `migrate` 一次性 job 来跑，而不是塞进 app 的启动命令。

---

## D10 解析器：PyMuPDF 1.28，版本钉 `>=1.26,<2`

**决策**：PDF 解析用 `pymupdf`（老名字 `fitz`），`uv add "pymupdf>=1.26,<2"` → 落地 1.28.2。

**理由**
- `get_text("dict")` 一次给出 block→line→span 三层 + 每层 bbox，D3 判"页眉页脚 / 双栏"要的坐标全在里面；
- `find_tables()` 直接给表格单元格（M4 转 Markdown 用），不必再引 camelot/tabula；
- 纯 wheel，不依赖系统 Poppler/Java，CI 里 `uv sync` 就能跑。

**为什么钉 `<2`**：PyMuPDF 2.x 会连带装 `pymupdf-layout`（拖 `onnxruntime` 1.31 + 版式模型）和
`pymupdf4llm`，实测多 ~200MB 镜像、`uv.lock` 多出 4 个包。W4 用不到版式模型，1.28 的 `find_tables()` 够用。

**代价**：PyMuPDF 是 **AGPL-3.0**。个人项目和开源仓库没问题；商用要么买商业授权，要么换
pypdfium2(BSD) + pdfplumber(MIT)。W5 决定"是否对外发布"时要复核这一条。

## D11 解析阶段不清洗，脏数据留给 D3

**决策**：D2 的产物 `ParsedDocument` **原样保留**页眉页脚、硬换行、被拍平的表格、页码字符串。
解析器只负责"字节 → 带页码和坐标的文本块"，一个字都不删。

**理由**
- 清洗规则（"页眉 = 页边距内跨页重复出现的行"）需要跨页统计，属于 D3 的职责；
- D2 先删的话，D3 想证明"删对了"就没有原始对照；
- 单测能钉住契约：`test_header_and_footer_are_kept_verbatim` 要求页眉页脚**必须还在**。

**代价**：D3 之前任何检索都带噪。所以 W4 的验收顺序必须是 D3 → D4，不能跳步。

**真实语料的证据**：央行报告第 31 页抽出来第一行是 `24`（页码），正文被硬换行切成多行，
表格被拍平成 `表1 / 中资大型银行① / 51640` —— 这三件正是 D3 要干的活。

## D12 Office 三件套的页码语义与 OCR 选型（D2 收口，2026-11-04）

**决定**：

1. **`.docx` 用虚拟分页**：python-docx 不给版面坐标（`body.iterchildren()` 只给顺序），
   Word 真正的分页由排版引擎算。我们按「显式分页符优先 + 每页 3000 字符预算」切虚拟页，
   `ParsedDocument.meta["page_mode"] = "synthetic"` 标明这是估算。
2. **`.pptx` 一 slide 一页**：PPT 本来就是"页"，`page_mode = "native"`，页码不含糊。
3. **图片走云 OCR**（DashScope `qwen-vl-ocr-latest`），不本地装 PaddleOCR：
   W4 的重点是"链路与元数据"，不是 OCR 精度；本地 PaddleOCR 要拖 onnxruntime/paddle 几百 MB，
   而我们已经有 DashScope key（embedding 用的就是它）。没配 key 时抛
   `OcrNotConfiguredError`，让调用方看到"该配什么"，而不是猜解析器坏了。

**代价（必须写下来，面试会追问）**：

- 虚拟页号 ≠ Word 里看到的页号：`chunks.page` 对 docx 是"第几个 3000 字窗口"。
  检索时给用户看"第 3 页"可能对不上原件 —— 所以 `meta["page_mode"]` 一定要跟着 chunk 走，
  前端在 synthetic 模式下改成"位置（第 N 段）"而不是"第 N 页"。
- 3000 字符/页是按 A4 + 小四号估算的，字号大或行距宽的文档会偏少页；
  反过来表格多的文档 3000 字符实际占的版面更多。这是**已知误差**，不是 bug。
- OCR 是**按次计费的外部调用**：一份 10 页扫描件就是 10 次请求，失败要重试、要限流，
  所以 `parse_image` 只做单图，批处理留给 D5 的流水线统一控速。

**实测（2026-11-04，21 份真实语料）**：PDF 11 份 455 页 / 637,742 字符；
Word 5 份 76 页（虚拟）/ 172,157 字符；PPT 5 份 102 页（原生）/ 95,137 字符；
合计 **21 份 / 633 页 / 905,036 字符**，全量解析 5.5s。
`.pptx` 里 `UAB-2026-dumontier-Keynote.pptx` 有 5 张真空白页，验证了"空页不崩、只记 `is_empty`"。

## D13 清洗策略：四条规则，四条代价

D2 的输出是"忠实但粗糙"的：页眉页脚都在、PDF 每个视觉行一个换行、表格拍平成带 `\t` 的文本、
PDF 没有标题层级。D3 只做四件事，每一件都记了代价：

| 步骤 | 规则 | 代价 |
| --- | --- | --- |
| 去页眉页脚 | 块在页面上下 8% 边缘带，且（是页码写法 **或** 数字归一后跨页重复 ≥ `max(2, 30% 页数)`） | 启发式必然误删；Word/PPT 没有纵向坐标，一律跳过（它们本来也没有"页眉块"） |
| 合并硬换行 | 两侧都是 ASCII 词字符才补空格，其余直粘；行尾连字符直接粘 | 行级位置丢失，引用粒度止步"块 + 页码"（与 D5 的 `chunks.page` 一致） |
| 表格转 Markdown | `\t` 分行内、`\n` 分行间 → 标准 Markdown 表格 | 单行表格退化成"只有表头"；单元格内换行被压成空格 |
| 标题层级推断 | 只对 `heading_level == 0` 的 text 块；认 `第X章`、`1.2`、`一、`、`（一）`、`（1）` | 只覆盖中文公文/技术文档惯例；PDF 标题不含编号时认不出，D4 退回按段落切 |

配套 schema 变更：**迁移 `w4_0002` 给 `chunks` 加 `kind`（text/table/notes + CHECK）**。
它不是给前端看的标签：表格里的数字必须整块给模型（不能被切散），PPT 备注是正文之外的额外素材
（不能混进同一片），D4 的切片器靠它选分支。

不做的事：不在清洗阶段删"看起来没用"的内容（相关性是检索阶段的事），不切片（D4），
不删页（页码是 D1 的 NOT NULL 约束，删页会让后续页码整体错位）。

## D14 切片算法：标题驱动 + 句子边界，重叠只在 size 处

D1 冻结了参数（`chunk_size=400 token` / `chunk_overlap=60 token`），这一节冻结**算法**。
参数决定"切多长"，算法决定"切在哪"——后者对检索质量的影响远大于前者。

| 遇到什么 | 怎么处理 | 为什么 |
|---|---|---|
| 标题块（`heading_level > 0`） | 立刻开新切片，标题成为新切片的第一行 | 命中后能立刻看出这段话属于哪一节；标题是文档自带的语义边界，比任何启发式都准 |
| 表格块 `kind="table"` | 整块独立成切片，**永不拆**，超预算也不拆，只打 `oversized` | 表格被拦腰切开等于信息全废；一张表的行列关系只有连在一起才有意义 |
| 演讲者备注 `kind="notes"` | 整块独立成切片 | 备注是口播词不是正文，混进正文会让向量"变味" |
| 普通正文 | 段落 → 句子 → 贪心装进预算 | 中文没有空格，句末标点是唯一可靠的语义锚点 |
| 单句超预算 | 二分找最长可行前缀硬切，`reasons` 记 `hard_split` | 比"整篇塞一个切片"强；但硬切是可统计的债务，不是设计 |
| 装不下 + 需要重叠 | 从缓冲区尾部取 ≤ `chunk_overlap` 的**整句**带进下一个切片 | 只带整句，不会从句子中间切断 |
| 跨过标题 | **不重叠** | 否则新章节的第一个切片带着上一节的尾巴，`section` 字段直接说谎 |

**token 计数为什么是估算的**：我们用的是 API embedding（通义 `text-embedding-v3`），
拿不到它的 tokenizer（没有公开词表）。所以定义 `TokenCounter` 协议 + 启发式默认实现
（CJK 1 字 1 token、拉丁 4 字符 1 token、数字 3 字符 1 token、标点不计），
误差约 ±15%。这个误差是被接受的：它只影响"切多长"，不影响"切在哪"，而 60 token 的
重叠本身就留了 15% 的余量。将来换成本地 bge-m3（有 tokenizer）时，实现一遍协议即可，
切片逻辑一行不改。

**代价**

1. `hard_split` 会让个别切片以半个句子结尾 —— 这是已知债务，靠 `reasons` 统计；
2. 表格不切意味着单张超大表格可能一次吃掉上千 token（`oversized=True` 标出来，D5 记日志）；
3. 标题驱动的前提是**标题被正确识别**：`CGEM_Successor_v0_5.docx` 这类没有用 Heading 样式、
   编号也不规范的文档，D3 拿到 0 个标题，D4 只能退化成"按段落切"；
4. 只看句子边界不看语义（主题漂移）—— 真正的语义切分要 embedding，那是 W6 的事，
   本周明确不做（D8 契约）。

**实测（2026-11-04，21 份真实语料 / 633 页）**：见 `scripts/chunk_report.py` 输出，
切片数、token p50/p90、表格切片数、超预算数、硬切片段数全部落在报告里。

## D15 索引幂等与向量复用（D5 实现决策）

**一句话**：以「整份文件」为幂等单位，向量分两层复用，事务边界留给调用方。

| # | 决策 | 为什么 | 代价（我认了） |
|---|------|--------|----------------|
| 1 | 幂等键是 `documents.content_hash`（文件字节的 sha256），不是文件名 | 同一份文件改名再传不该产生第二份向量；反过来同名不同内容必须重灌 | 内容改一个字节就整份重算（切片级幂等要等 D6 做增量更新） |
| 2 | 已存在同 hash 的 document 直接 `skipped=True` 返回，不重写 | `db` 里 `documents.content_hash` 本来就有唯一约束，重复插入会被拒；先查再回比"插了再捕异常"干净 | 命中跳过时索引时间会"看起来为 0"，报表要单独统计 skipped |
| 3 | 第一层复用：本轮内存缓存（`MemoryEmbeddingCache`） | 同一份文档里重复段落很常见，同一段文本第二次不该再花钱 | 进程结束即失效，只省同一轮 |
| 4 | 第二层复用：库里 `chunks.content_hash + embedding IS NOT NULL` | 跨次运行的第二层缓存，重新索引整库时只算新增文本 | 多一次 `SELECT ... WHERE content_hash IN (...)`；切片文本改动 1 个字就换 hash，复用失效（设计如此） |
| 5 | 不做 Redis 缓存 | 向量是"内容哈希 → 永久有效"的纯函数结果，Redis 的 TTL/淘汰语义会引入"缓存过期但向量仍有效"的矛盾 | 多进程并发时每个进程各算一遍冷启动那部分 |
| 6 | `index_document` 只 `flush()` 不 `commit()`，事务由调用方开 | 一份文档 1000 个切片要么全进要么全不进，半成品切片会让检索结果错乱 | 调用方必须记得包 `async with session.begin()`；写错了会自动提交/回滚时机不明 |
| 7 | 失败文档不留 `status='failed'` 记录 | D5 的入口是命令行脚本，失败原因打到 stderr 就够；`failed` 状态是 D6 上传接口（HTTP）才需要的"可查询失败态" | 脚本失败后库里查不到"这份曾经失败过"，重跑才知道 |
| 8 | `embedding` 允许 NULL 但本模块写完就一定有值 | 让 D4 的切片与 D5 的向量化解耦：切片可以先入库、向量慢慢灌 | 任何绕过本模块直接插切片的地方都可能留 NULL，靠 `index_smoke.py` 的 `embedding IS NULL` 断言兜底 |

**为什么 `EMBEDDING_BATCH_SIZE` 卡在 10**：通义 `text-embedding-v3` 单批上限 10 条，超了直接 `InvalidParameter`。
这是服务端硬限制，不是调优参数，所以 `Field(10, ge=1, le=10)` 把上界写死；想换供应商要同时改 `dashscope.py` 的 `_MAX_BATCH`。

**为什么要有 `HashEmbedder`**：没有 `EMBEDDING_API_KEY` 时，`index_smoke.sh` 仍然要能验证
"切片 → 写入 → HNSW 近邻 → 幂等"整条管道。哈希向量没有语义，但**维度、顺序、入库、索引、
余弦距离**全都能验；检索质量另说。这也是为什么它放在 `src/` 而不是测试目录。

## D16 检索接口与上传（W4-D6 上半）

| # | 决策 | 选择的理由 | 代价 |
| --- | --- | --- | --- |
| 1 | 端点独立成 `register_rag_routes(app)`，不在 `create_app()` 里加闭包 | `main.py` 已 640 行；独立模块让路由可单独 import、单独测 | 多一个模块级函数调用，和 `main.py` 的"工厂里全是闭包"风格不一致 |
| 2 | 重复上传返回 **200 + `created=false`**，不是 409 | 幂等语义：客户端拿到同一个 `document_id` 继续用，不用写错误分支 | 监控里 200 与 201 要分别统计，否则看不出"重复上传率" |
| 3 | 体积校验放在 `save_upload()` 里，和写盘同一个函数 | 新加路由不可能忘了校验（唯一写用户数据的地方） | 需要把 `MAX_UPLOAD_BYTES` 从路由里挪到 `upload.py` |
| 4 | 文件名"basename + 白名单字符 + 保留扩展名 + 内容哈希前缀" | 挡住 `../`、绝对路径、超长名；内容寻址让重复上传不占额外磁盘 | 落盘名和原名不同，溯源要看 `documents.filename`（存的是落盘名） |
| 5 | 检索排在 `embedding <=> :vector` 上，`WHERE embedding IS NOT NULL` | 和 D4 的 `vector_cosine_ops` 一致才会走 HNSW；过滤 NULL 避免白占 `LIMIT` | 过滤条件让优化器可能放弃索引（filtered HNSW 的精度问题留 W5） |
| 6 | `embedding_provider` 增加 `hash` 取值 | 无 key 环境能跑通"上传 → 检索"冒烟，CI/本机都能验 | `hash` 向量无语义，容易让人误以为检索质量可用（文档和 `--help` 都写明） |
| 7 | `get_indexer` / `get_searcher` 包成可替身依赖 | 单测不需要假 `AsyncSession`，只替两个可调用对象就能验 HTTP 契约 | 多一层间接；真库链路由 `scripts/api_smoke.sh` 单独覆盖 |
| 8 | 上传端点是事务边界（`index_document` 只 flush，端点 commit） | "解析成功、向量化失败"不会在库里留半份文档 | 一次上传要等整份文件处理完才提交，大文件事务较长 |

**为什么 `skipped` 用 200**：409 Conflict 的语义是"你的请求和服务器当前状态冲突，需要你改请求"；
而重复上传是"我已经有了，给你 id"，客户端不需要改任何东西。用 200 + 布尔字段，
前端只需要判断 `created` 一个字段，不用同时处理两种成功状态码。

## D17 检索调试页：一个原生 HTML 页面，五个 tab（W4-D6 下半）

| # | 决策 | 选择的理由 | 代价 |
| --- | --- | --- | --- |
| 1 | 页面仍是一个字符串常量（`src/lab/api/page.py`），不引入前端工具链 | 目标是"能被验证的后端"，不是 UI 产品；零构建 = CI 里没有 node 步骤 | 页面无法组件化，改一处要读 650+ 行 |
| 2 | 检索区只暴露 `top_k`（1–20），不暴露 distance 阈值 | 阈值要按语料和 embedding 调，现在没有评测集，暴露阈值等于请人乱调 | 前端只能看排序，不能"过滤掉明显不相关的" |
| 3 | 命中同时显示 `distance` 与 `score = 1 - distance` | distance 是原始量（余弦距离），score 更符合人对"相关性"的直觉 | 两个数容易让人误以为 score 是概率，所以页面写清公式 |
| 4 | 高亮在**纯文本**上按 `indexOf` 切段，逐段 `esc` 后才拼 `<mark>` | 先整段转义再拼标签会和"把用户输入当 HTML"打架，先切段永远不会 | 只支持字面量子串，不做分词高亮 |
| 5 | 上传同步返回，不做后台任务队列 | W4 契约里没有异步任务；同步才有确定的状态码（201/200/4xx） | 大文件要等整份处理完，长事务风险留给 W5 |
| 6 | 页面断言写成 `tests/api/test_page_rag.py` 的字符串/集合检查 | 没有前端测试框架，但"契约漂移"能被测出来（见下） | 只能测"有没有"，测不了"好不好用" |

**为什么 `accept` 列表要和 `SUPPORTED_SUFFIXES` 交叉测试**：页面里的
`accept=".pdf,.docx,..."` 是手写的，后端 `SUPPORTED_SUFFIXES` 是从 `_PARSERS` 派生的。
两边漂移的后果很具体：用户能选中一个必然返回 415 的文件。测试直接拿
`set(SUPPORTED_SUFFIXES)` 和页面 `accept` 解析出来的集合比，改后端忘了改页面就会红。

## D18 真实 embedding：92 秒、337k tokens、约 ¥0.17（2026-11-04 实测）

`hash` 替身只能证明"管道通"，语义质量必须用真模型验。W4 收口后拿到 DashScope key，做了一次全量重灌，并用同一批 query 做了前后对照。

### 全量重灌（21 份 / 1587 切片）

| 指标 | 实测 |
| --- | --- |
| 语料 | 21 份 / 633 页 → 1587 个切片 |
| 模型 | `text-embedding-v3`，`dim=1024`（与表结构 `vector(1024)` 一致，`ensure_embedding_dim` 会拦不一致） |
| 批次 | `EMBEDDING_BATCH_SIZE=10`（DashScope 硬上限）→ **166 次请求** |
| tokens | **337,128**（≈212 token/切片） |
| 单批延迟 | p50 **494ms** / 平均 495ms / 最慢 784ms |
| 全量耗时 | **92.2s**（单进程串行，≈17 切片/秒） |
| 成本 | 337,128 × ¥0.5/百万 = **≈¥0.17**（[官方价目表](https://help.aliyun.com/zh/model-studio/text-embedding-v3)，华北 2 文本输入） |
| 限流余量 | 实测 ~108 请求/分、~220k token/分，远低于 1800 RPM / 1.2M TPM |

### hash 替身 vs 真实向量（同一批 6 条 query，top-5，走生产 `search_chunks`）

| query | hash top-1 | 真实 top-1 |
| --- | --- | --- |
| 央行怎么看待流动性投放 | `arxiv-2109.01652` p20 · d=0.906 | `pbc-…2026q2` p22 · **d=0.315** |
| 注意力机制解决了什么问题 | `TELLER_ISWC2026.pptx` p19 · d=0.906 | `arxiv-1706.03762` p2 · **d=0.411** |
| 怎么做稠密段落检索 | `pbc-…2026q2` p42 · d=0.889 | `arxiv-2004.04906` p8 · **d=0.399** |
| 住房公积金的缴存比例怎么定 | `pbc-…2026q2` p23 · d=0.891 | `pbc-…2024q2` p11 · **d=0.429** |
| how to improve retrieval recall | `arxiv-2005.11401` p5 · d=0.903 | `arxiv-2005.11401` p8 · **d=0.373** |
| 为什么要做数据要素市场化配置 | `pbc-…2025q1` p7 · d=0.884 | `pbc-…2026q2` p39 · **d=0.418** |

top-1 平均余弦距离 **0.896 → 0.391**，区间 0.884–0.906 → 0.315–0.429。文件级：hash 6 条**全部错**（距离集中在 0.88–0.91，等于在 1587 条里随机抽），真实向量 **5 条对**（`注意力机制` → attention、`稠密段落检索` → DPR、`retrieval recall` → RAG 原文页、两条央行问题 → 央行报告）；第 4 条落到央行报告的"贷款利率表"，主题相邻但没答到"缴存比例"——**这类"相关但没答到"的失败只有加了 rerank / 评测集（W5/W6）才治得好**。

### 三条口径（写进约定，不是随口一说）

1. **W4 验收数字一律用真实向量**；`hash` 只保留"无 key 时跑通链路 + CI 冒烟"的用途（`EMBEDDING_PROVIDER=hash`），不能被当成检索质量的证据。
2. `EMBEDDING_BATCH_SIZE=10` 是**硬上限**而不是建议值；单进程真实吞吐 ≈17 切片/秒。
3. 成本按 token 计：本语料全量重灌 ¥0.17；改 `chunk_size` 必须整份重算 —— D4 说的"参数改了要重灌"在这里兑现成钱和时间。

### 代价与已知局限

- 每次检索都要**实时** embed 一条 query：`/v1/search` 端到端 190–260ms 里 embedding 占大头，HNSW 检索本身 < 10ms。要降延迟得加 query 缓存或换更小的模型。
- 只测了 21 份 / 1587 切片的小样本；10 万切片的重灌时间与成本是**线性外推**，没有实测。
- 没做批内并发：单进程串行 92s；加并发要自己控 RPM/TPM，而且要重测延迟（本机走代理，已含代理开销）。
- 重灌是"清库重来"（`delete(Document)` 级联删 chunks）。生产环境要停机窗口或双写切流量，W4 不实现。
- 计量在脚本里（`subclass DashScopeEmbedder` 抓 `usage.total_tokens`），没有进 `usage_events` 表 —— 成本账本统一在 W6 做。

## 待办清单（D1 收口已完成，2026-11-04 实测）

- [x] `docker compose up -d postgres` + `alembic upgrade head` 跑通 —— `scripts/db_smoke.sh` 六步 PASS，往返 61ms
- [x] 表结构验证 —— `chunks.embedding` 落地为 `vector(1024)`，`ix_chunks_embedding_hnsw` 的 `pg_index.indisvalid/indisready` 都为真
- [x] `.env.example` 补 `DATABASE_URL` / `REDIS_URL` / `EMBEDDING_*`（`.env` 由开发者自己补，仓库里不带）
- [x] `bash scripts/check.sh` 全绿 —— 151 passed / 93.83% / ALL CHECKS PASSED
- [x] 新依赖进 `uv.lock`（sqlalchemy 2.1.6 / alembic 1.20.1 / psycopg 3.3.7 / pgvector 0.5.1），镜像 239MB → 355MB

D2 阶段的解析器选型见 D10/D11。

---

## W4 收口自查（2026-11-04）

课程对 W4 的四条交付物，逐条对照实测（细节见 `docs/decisions-w4.md` 的 D1–D17 与 README 状态行）：

| 交付物 | 实测 |
| --- | --- |
| 全链路可跑 | `POST /v1/documents`（201 新建 / 200 幂等）→ 解析 → 清洗 → 切片 → 向量化 → 入库；`GET /v1/search` 返回带溯源的 Top-K。`scripts/api_smoke.sh` 六步 + `scripts/page_smoke.sh` 全绿 |
| 真实文档 ≥15 份 | **21 份**：PDF 11（arXiv 英文 5 + 央行货币政策报告 中文 6）/ Word 5 / PPT 5，合计 633 页、905,036 字符；来源与许可见 `_corpus/SOURCES.md`（仓库外） |
| 元数据完整到页码 | `chunks.page` NOT NULL + `CHECK (page >= 1)`；`chunks.kind`（text/table/notes）由 `w4_0002` 落成 CHECK；`chunks.section` 存 heading_path，`meta` 里还有 `page_end` / `block_numbers` / `oversized` / `reasons` |
| 检索调试界面 | `/` 第五个 tab：选文件 → 上传入库 → 输入查询 → Top-K 结果卡片（文件名 / 页码 / 章节 / kind / distance / score + 命中词高亮）；无外部依赖，离线可用 |

**数字快照**：1587 个切片（21 份语料）、`text 1524 / notes 39 / table 24`、0 空向量、0 维度不符、全量入库幂等（第二次 0 新增 / 21 跳过）、HNSW `m=16 / ef_construction=64 / vector_cosine_ops`。
**真实向量（D18）**：`text-embedding-v3` 全量重灌 166 次请求 / 337,128 tokens / 92.2s / ≈¥0.17；同一批 query 的 top-1 平均余弦距离 **0.896 → 0.391**，文件级命中 0/6 → 5/6。
测试数与覆盖率以 README 顶部状态行为准（每次合入都会变，写死会过期）。

**W4 明确留给后面的事**（不是遗漏，是契约）：filtered HNSW 的过滤精度、中文 BM25 分词器（`pgvector/pgvector:pg16` 镜像没有 zhparser）、rerank、引用溯源成品、多轮对话、`/admin/*` 鉴权、并发压测 —— 全部在 W5/W6 或 M5 的清单上。

## 翻案记录

（暂无。要改上面的任何一条，在这里加一行：日期 / 改了哪条 / 为什么 / 用什么数字证明。）
