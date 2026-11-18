"""token 估算的实现搬到了 `lab.core.tokens`，这里只做转出。

为什么搬走：`lab.agent.compaction` 也要按 token 判断「历史是不是太长了」，而
`lab.agent` 不该依赖 `lab.rag` —— 那会把 RAG 的配置和数据库依赖拖进 agent 的
import 图，只为借一个纯函数。搬过去之后两边共用同一份估算口径；两份实现迟早
会漂移，而症状是「预算明明够却提前压缩」或者「以为没超结果超窗」，两种都很难查。

对外名字一个没变（`TokenCounter` / `estimate_tokens` / `heuristic_counter`），
所以 `lab.rag.chunking` 的导出与既有测试都不用改。
"""

from lab.core.tokens import TokenCounter, estimate_tokens, heuristic_counter

__all__ = ["TokenCounter", "estimate_tokens", "heuristic_counter"]
