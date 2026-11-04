"""分词器：CJK bigram、拉丁词、归一化、长度上限。

这些用例把 W5-D1 的决策钉成测试：如果哪天有人把 bigram 换成 jieba，
这里会红，提醒他同时重建 `chunk_terms`（分词口径变了，旧词频就作废了）。
"""

from __future__ import annotations

from lab.db.models import MAX_TERM_LEN
from lab.rag.lexical.tokenizer import MAX_TOKEN_LEN, term_frequencies, token_count, tokenize


def test_cjk_uses_bigrams() -> None:
    # 6 个汉字 → 5 个 bigram。单字和 trigram 都不产出，口径唯一才好解释。
    assert tokenize("流动性投放") == ["流动", "动性", "性投", "投放"]


def test_single_cjk_char_is_kept_as_unigram() -> None:
    # 只有一个字时没有相邻对可拼，退化成单字（否则"我"这种查询会 0 命中）。
    assert tokenize("我") == ["我"]


def test_ascii_words_are_lowercased() -> None:
    assert tokenize("BM25 Retrieval") == ["bm25", "retrieval"]


def test_mixed_text_keeps_original_order() -> None:
    assert tokenize("央行2025年M2数据") == ["央行", "2025", "年", "m2", "数据"]


def test_punctuation_and_whitespace_are_dropped() -> None:
    assert tokenize("你好，世界！\n\t retrieval.") == ["你好", "世界", "retrieval"]


def test_fullwidth_is_normalized() -> None:
    # NFKC 把全角字母/数字折成半角，避免"ＡＢＣ"与"abc"被当成两个词。
    assert tokenize("ＡＢＣ１２３") == ["abc123"]


def test_hyphen_splits_ascii_words() -> None:
    # `state-of-the-art` 里连字符是边界，最终由 [0-9a-z]+ 再切一遍。
    assert tokenize("state-of-the-art") == ["state", "of", "the", "art"]


def test_overlong_token_is_dropped() -> None:
    assert tokenize("a" * 50) == []


def test_empty_text_produces_no_tokens() -> None:
    assert tokenize("") == []
    assert tokenize(" \n\t ") == []


def test_term_frequencies_counts_repeats() -> None:
    assert term_frequencies("流动性投放 流动性") == {
        "流动": 2,
        "动性": 2,
        "性投": 1,
        "投放": 1,
    }


def test_token_count_is_the_bm25_document_length() -> None:
    assert token_count("流动性投放") == 4
    assert token_count("") == 0


def test_token_length_matches_column_width() -> None:
    # 词条长度上限必须等于 chunk_terms.term 的列宽，否则超长词条入库直接报错。
    assert MAX_TOKEN_LEN == MAX_TERM_LEN
