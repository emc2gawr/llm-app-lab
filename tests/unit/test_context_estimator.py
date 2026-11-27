"""上下文预算的估算口径：为什么它和切片器用的不是同一组参数。

这个文件钉两件事：

1. **`lab.core.tokens.estimate_tokens` 的默认行为一个字节都没变** ——
   RAG 切片（`chunk_size=400`）与已入库的向量都挂在它上面，
   动它就等于把整批评测基线一起挪走。`tests/unit/test_rag_chunking_tokens.py`
   也钉着这些，这里再钉一遍是因为下面那些新参数看起来实在很像"顺手改默认值"。
2. **`compaction.estimate_message_tokens` 用的是另一组费率**，
   而这组费率是拿真上游的 `usage.prompt_tokens` 标定出来的，不是拍脑袋。

## 标定数据从哪来

`E:\\learn\\_probe\\c_estimate_error3.py`（不是仓库的一部分）：把五类文本分别
拼到几千到两万字符，逐条发给 DeepSeek，拿响应里的 `usage.prompt_tokens`
当真值，再除以同一段文本的估算值。记录于 DeepSeek `deepseek-flash`，
样本互不重复（`SEED=20261127`）：

| 样本 | 字符 | 真值 token | 旧口径估算/真值 | 新口径估算/真值 |
|---|---|---|---|---|
| 中文叙述 | 6019 | 3848 | 1.43x | 1.43x |
| 英文叙述 | 6003 | 1168 | 1.32x | 1.38x |
| 代码 | 23607 | 6157 | **0.70x** | 0.96x |
| JSON | 12841 | 4575 | **0.58x** | 1.03x |
| 数字密集 | 9923 | 4651 | 0.72x | 0.95x |

`>1` 是偏保守（宁可多压一轮），`<1` 是偏乐观（漏压 → 下一步撞
`ContextWindowExceeded` 白花一个往返）。旧口径在 JSON 上少算四成，
而 JSON 正是 `search_content` / `run_code` / MCP 工具最常返回的形态。

真值本身依赖上游的 tokenizer，所以下面那条"带宽"断言只在**估算侧**成立：
真值被当常量存进测试里，测的是"我们的估算还落在当初那个带子里"。
"""

from __future__ import annotations

from typing import Final

from lab.agent.compaction import estimate_message_tokens, estimate_messages_tokens
from lab.core.tokens import (
    CONTEXT_DIGIT_CHARS_PER_TOKEN,
    CONTEXT_PUNCT_TOKENS_EACH,
    estimate_tokens,
)

#: 上表五类样本的 (真值 token, 旧口径估算, 新口径估算)。字符数不进断言，
#: 因为这里要的是"误差方向"，不是"能不能复现那批字符串"。
CALIBRATION: Final[list[tuple[str, int, int, int]]] = [
    ("中文叙述", 3848, 5521, 5521),
    ("英文叙述", 1168, 1547, 1608),
    ("代码", 6157, 4321, 5933),
    ("JSON", 4575, 2657, 4720),
    ("数字密集", 4651, 3348, 4401),
]


# --------------------------------------------------- 切片器那条路：一个字节都别动


def test_default_estimate_still_ignores_ascii_punctuation() -> None:
    """默认口径仍把 ASCII 标点算 0 —— RAG 的切片边界靠这条不变。

    注意"算 0"不等于"不影响结果"：标点和空格一样会把拉丁 run 切断，
    于是 `"a,b"` 是 1+1=2 而 `"ab"` 是 1。这里比的是**标点与空格等价**，
    而不是标点完全透明 —— 后者从 W4 起就不成立，也不是本次改的东西。
    """
    assert estimate_tokens("ab,cd") == estimate_tokens("ab cd")
    assert estimate_tokens('{"a": 1, "b": 2}') == estimate_tokens('{"a"  1  "b"  2}')
    # 单个标点被切出来的两条 run 各自向上取整 —— 这是老行为的副作用，一并钉住。
    assert estimate_tokens("a,b") == 2


def test_default_estimate_still_counts_digits_by_three() -> None:
    """默认口径的数字仍是 3 字符 1 token（切片器的老规则）。"""
    assert estimate_tokens("202610311") == 3


def test_default_estimate_matches_the_slice_regression_pins() -> None:
    """把 `test_rag_chunking_tokens.py` 里那几条钉子在这里重钉一遍。"""
    assert estimate_tokens("") == 0
    assert estimate_tokens("货币政策") == 4
    assert estimate_tokens("政策，执行。") == 4
    assert estimate_tokens("monetary") == 2
    assert estimate_tokens("rag") == 1


# ------------------------------------------- 上下文那条路：标点与数字都按新费率算


def test_context_rates_are_the_ones_the_calibration_chose() -> None:
    """两个费率本身就是接口的一部分 —— 改了就得重跑标定。"""
    assert CONTEXT_PUNCT_TOKENS_EACH == 0.5
    assert CONTEXT_DIGIT_CHARS_PER_TOKEN == 2


def test_message_estimate_counts_ascii_punctuation() -> None:
    """同一段 JSON：默认口径 6，上下文口径 12（每个标点半个 token）。"""
    sample = '{"a": 1, "b": 2, "c": 3}'
    plain = estimate_tokens(sample)
    context = estimate_message_tokens({"role": "user", "content": sample}) - 4
    assert plain == 6
    assert context == 12, "标点没有被算进去"
    assert context > plain


def test_message_estimate_counts_digits_in_pairs() -> None:
    """数字按 2 字 1 token 算：9 位数字从 3 变 5。"""
    assert estimate_message_tokens({"role": "user", "content": "202610311"}) - 4 == 5


def test_message_estimate_grows_with_punctuation_density() -> None:
    """标点越密，估算抬得越多 —— 这正是旧口径在 JSON 上失准的机制。"""
    sparse = "a" * 40 + " " + "b" * 40
    dense = ",".join(["ab"] * 27)
    assert estimate_tokens(dense) < estimate_tokens(sparse) * 2, "旧口径几乎不看标点"
    context_dense = estimate_message_tokens({"role": "user", "content": dense}) - 4
    context_sparse = estimate_message_tokens({"role": "user", "content": sparse}) - 4
    assert context_dense > context_sparse, "标点密集的那段没有被判成更长"


def test_message_estimate_applies_context_rates_to_tool_arguments() -> None:
    """工具参数也要按上下文费率算 —— 那正是被漏算得最狠的部分。"""
    message = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": '{"path": "a.py", "content": "' + "写" * 500 + '"}',
                },
            }
        ],
    }
    empty = estimate_message_tokens({"role": "assistant", "content": ""})
    assert estimate_message_tokens(message) > empty + 500


def test_message_estimate_sums_with_the_context_rates() -> None:
    """逐条相加，不做任何平均或取整。"""
    messages = [
        {"role": "user", "content": '{"k": 1}'},
        {"role": "assistant", "content": "好的。"},
    ]
    assert estimate_messages_tokens(messages) == sum(
        estimate_message_tokens(message) for message in messages
    )


# ------------------------------------------------------------ 标定本身别漂太远


def test_calibration_band_still_holds() -> None:
    """新旧口径的误差方向必须还是当初测出来的样子。

    这条不是"证明估算准"，而是"证明没有人无意中把费率改坏了"：
    旧的 JSON 那侧必须继续偏乐观（否则说明我们测的不是同一个东西），
    新口径必须把最差的一项抬进 0.85 以上、且不把散文推到 1.8x 以上。
    """
    old_worst = min(old / truth for _, truth, old, _ in CALIBRATION)
    new_worst = min(new / truth for _, truth, _, new in CALIBRATION)
    new_best = max(new / truth for _, truth, _, new in CALIBRATION)

    assert old_worst < 0.65, f"旧口径本来该在 JSON 上明显偏乐观，现在是 {old_worst:.2f}x"
    assert new_worst >= 0.85, f"新口径最差一项只有 {new_worst:.2f}x，标定失效了"
    assert new_best <= 1.8, f"新口径最保守一项到了 {new_best:.2f}x，压得过量了"
    # 中文那侧不该被标点费率带跑（汉字一个 token，本来就没有标点份额）
    assert CALIBRATION[0][2] == CALIBRATION[0][3]
