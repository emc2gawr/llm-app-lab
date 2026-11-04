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

## 待办清单（D1 收口已完成，2026-11-04 实测）

- [x] `docker compose up -d postgres` + `alembic upgrade head` 跑通 —— `scripts/db_smoke.sh` 六步 PASS，往返 61ms
- [x] 表结构验证 —— `chunks.embedding` 落地为 `vector(1024)`，`ix_chunks_embedding_hnsw` 的 `pg_index.indisvalid/indisready` 都为真
- [x] `.env.example` 补 `DATABASE_URL` / `REDIS_URL` / `EMBEDDING_*`（`.env` 由开发者自己补，仓库里不带）
- [x] `bash scripts/check.sh` 全绿 —— 151 passed / 93.83% / ALL CHECKS PASSED
- [x] 新依赖进 `uv.lock`（sqlalchemy 2.1.6 / alembic 1.20.1 / psycopg 3.3.7 / pgvector 0.5.1），镜像 239MB → 355MB

D2 阶段的解析器选型见 D10/D11。

---

## 翻案记录

（暂无。要改上面的任何一条，在这里加一行：日期 / 改了哪条 / 为什么 / 用什么数字证明。）
