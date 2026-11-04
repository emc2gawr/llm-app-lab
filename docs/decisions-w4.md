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

## 待办清单（D1 收口时要回来勾掉）

- [ ] `docker compose up -d postgres` + `alembic upgrade head` 跑通
- [ ] `\d+ chunks` 能看到 `VECTOR(1024)` 和 HNSW 索引
- [ ] `.env` / `.env.example` 补 `DATABASE_URL` / `REDIS_URL` / `EMBEDDING_*`
- [ ] `bash scripts/check.sh` 全绿，覆盖率不降
- [ ] 新依赖进 `uv.lock`，镜像体积变化记录到 D1 汇报里

---

## 翻案记录

（暂无。要改上面的任何一条，在这里加一行：日期 / 改了哪条 / 为什么 / 用什么数字证明。）
