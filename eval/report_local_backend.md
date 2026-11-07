# 本地推理后端专项（W6-D5 副产物）

> 这份报告不是评测主报告。主报告（`eval/report_baseline.md`、`eval/report_generation.md`、
> `eval/report_experiments.md`）里的数字**全部来自 DashScope `text-embedding-v3`（1024 维）
> + `qwen3-rerank`**，那套数字保持原样、可复现、可横向比较。
> 本文只回答一个问题：**换成完全本地的链路还跑得动吗，代价是多少。**

## 为什么要换

W6-D5 做到一半，DashScope 账号欠费（`Arrearage`，HTTP 400），所有需要 embedding 的
步骤——重灌索引、跑基线、跑 `/v1/ask`——全部中断。本地模型的直接好处是**评测不再依赖
付费账号**：重灌 1587 个切片 105 次调用、跑一遍四模式基线 12 次 embedding + 120 次精排，
零成本、可反复试。

## 选型依据（为什么是这两个模型）

| 候选 | 维度 | 结论 |
|---|---|---|
| `text-embedding-qwen3-embedding-4b` | 2560 | ❌ 出局：pgvector 0.8.7 的 HNSW 索引上限 2000 维，实测报 `column cannot have more than 2000 dimensions for hnsw index` |
| `text-embedding-nomic-embed-text-v1.5` | 768 | ❌ 出局：比 `vector(1024)` 小，无法向上兼容 |
| **`text-embedding-qwen3-embedding-0.6b`** | **1024** | ✅ 与 `chunks.embedding vector(1024)` 和现有 HNSW 索引完全匹配，**零迁移、无需截断** |
| `qwen3-reranker-0.6b` | — | ⚠️ 可用但细粒度判别只有 2/4 |
| **`qwen3-reranker-4b`（关 reasoning）** | — | ✅ 细粒度 **4/5**，稳定（多次调用偏差 0.00000000） |

两条踩过的坑，已写进代码 docstring：

1. **4b 若按 reasoning 模型加载，`logprobs` 返回 `null`**，打分彻底失效。实现里显式传
   `chat_template_kwargs={"enable_thinking": False}`，不依赖在 LM Studio 界面点对开关。
2. **`yes` / `Yes` / `YES` 是不同 token，概率必须相加不能覆盖**。第一版按小写折叠，
   `P(yes)` 被从 0.9838 覆盖成 0.2，把正确答案排到第 2 —— 这是本地精排最严重的 bug。

LM Studio 只暴露 OpenAI 兼容的 `/v1/embeddings` 与 `/v1/chat/completions`，**没有 `/v1/rerank`**，
所以本地精排走 `chat/completions` + `logprobs` + `top_logprobs=20`，
取 `p_yes / (p_yes + p_no)` 作为相关性分数。

## 指标对比（同一批 120 条题、同一套 1587 切片、chunk_size 400 / overlap 60）

### 云端基线（DashScope `text-embedding-v3` + `qwen3-rerank`）

| 模式 | R@1 | R@5 | R@10 | H@5 | MRR | 平均耗时 |
|---|---|---|---|---|---|---|
| `vector` | 0.4667 | 0.8263 | 0.9105 | 0.8737 | 0.6477 | 5 ms |
| `bm25` | 0.2912 | 0.5211 | 0.5895 | 0.5368 | 0.4298 | 9 ms |
| `hybrid` | 0.4193 | 0.7895 | 0.9281 | 0.8105 | 0.6045 | 14 ms |
| `hybrid_rerank` | 0.7123 | 0.9421 | 0.9632 | 0.9684 | 0.8794 | 296 ms |

### 本地（`qwen3-embedding-0.6b` + `qwen3-reranker-4b`）

| 模式 | R@1 | R@5 | R@10 | H@5 | MRR | 平均耗时 |
|---|---|---|---|---|---|---|
| `vector` | 0.4509 | 0.7561 | 0.8561 | 0.7895 | 0.6365 | 5 ms |
| `bm25` | 0.2912 | 0.5211 | 0.5895 | 0.5368 | 0.4298 | 10 ms |
| `hybrid` | 0.4825 | 0.7789 | 0.8579 | 0.8105 | 0.6377 | 15 ms |
| `hybrid_rerank` | 0.6228 | 0.8947 | 0.9211 | 0.9263 | 0.7854 | 1052 ms |

### 差值（本地 − 云端，Recall@5）

| 模式 | 云端 | 本地 | 差值 |
|---|---|---|---|
| `vector` | 0.8263 | 0.7561 | **-0.0702** |
| `bm25` | 0.5211 | 0.5211 | **+0.0000** |
| `hybrid` | 0.7895 | 0.7789 | **-0.0105** |
| `hybrid_rerank` | 0.9421 | 0.8947 | **-0.0474** |

**结论：本地链路可用，但整体低约 5 个百分点。** 这个差距**不能**归因于 D5 的两个修复
（修复只会往上抬），而是 embedding 模型本身的能力差 —— 0.6b 是 1024 维小模型，
云端 `text-embedding-v3` 在中文公文与英文学术混排语料上更强。

**这个对比本身也不严格**：两套 embedding 的语义空间不同，`R@k` 只能读作
「各自在自己后端上的召回转况」，不能读作「模型 A 比模型 B 强 5pp」。
要严格比，得用同一批检索结果做人工相关性判定，那是另一个实验。

## 重映射：换后端必须同步改 gold id（这条最容易被忘，症状最误导）

`--reset-index` 会整表删除重建 `documents` / `chunks`，**自增主键全部重排**。
而 `eval/dataset.jsonl` 里存的是具体 `chunk_id`（如 175、1424）。
不重映射的表现是 **R@1/R@5/MRR 全部精确等于 0.000**——不是「变差一点」，是精确的零。

本轮实测的重映射结果：

```
数据集 120 条，快照 72 个旧切片
快照参数 chunk_size=400 overlap=60
新库 1587 个切片，映射键 1587 个
重灌后 gold 指向错误内容的引用数：116
重映射成功 116 个引用，失败 0 个

已写回 /home/dev/code/llm-app-lab/eval/dataset.jsonl
```

映射键用 `(filename, chunk_index)` 加 `content_hash` 二次校验 —— 两者都对上才改，
对不上直接报错退出，不做「尽力而为」的猜测。

**一个例外**：`t-001` 的哈希必然不同。那张表格在 D5 之前存的是私用区码点，
D5 的 `normalize_symbols` 把它换成了 ✓/✗，所以**内容合法地变了**。
比较前先对旧内容跑一遍 `normalize_symbols` 才能判「按当前清洗口径等价」——
不做这一步，120 条里恰好最该修的那条反而改不过去。

## 符号修复到底带来了多少检索增益（单变量对照）

整体指标的前后差**无法归因到符号修复**（同时换了 embedding 模型，两个变量混在一起）。
所以单独做了只改一个变量的对照：同一段表格、同一个 embedder、同一个问题，
唯一差别是数据格是私用区码点还是 ✓/✗。

```
问题：在那张三种能力维度对比表里，哪一行只有最后一种方案是打勾的？

表格数据格两种形态：
  原始（私用区码点）：'Persistent identification\t\uf050\t\uf050\t\uf050'
  修复后（✓/✗）：     'Persistent identification\t✓\t✓\t✓'

与问题的 cosine 相似度（越高越可能被召回）：
  修复后 ✓/✗  : 0.368440
  原始 PUA     : 0.329183
  提升         : +0.039258

干扰项（同 PPT 其他页正文）：
  0.294486  In this work we present the aFDO concept, an ext…
  0.349664  The FAIR principles require findable, accessible…
  0.317578  Nanopublications package assertions with provena…

embedding 调用次数：2
```

**这才是符号修复的净效果**：修复前，那张表格（0.3292）比同页的干扰段落（0.3497）
**还低**，结构上不可能被召回；修复后升到 0.3684，超过所有干扰项。
t-001 从「永远检不到」变成「有机会检到」，但受限于本地 0.6b embedding 的整体水平，
本轮基线里它仍未进 top-5 —— 这是模型能力问题，不是清洗问题。

## 局限

1. **本地与云端的数字不可横比**：两套 embedding 语义空间不同，见上文说明。
2. **只有一次运行**：本地 embedding 有极小的非确定性（4b 精排实测偏差 0.00000000），
   未做多次重复取均值。
3. **本地精排没有 token 计量**：`LocalRerankClient.tokens` 恒为 0，所以报告里
   `rerank_tokens` 显示 0。云端那套是 706932 tokens。
4. **本地模型吃显存**：4b 精排与 0.6b embedding 同时加载需要约 5 GB，
   本机 8 GB 内存的 WSL 里必须把模型跑在宿主机（`127.0.0.1:1234`），不能在 WSL 内起服务。
5. **`t-001` 仍未命中**：符号修复解决了「文本里没有答案」，但没有解决「小模型召不回」。
