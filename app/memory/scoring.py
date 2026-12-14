"""记忆检索打分：legacy `agent/memory/models.py` 的逐公式移植（零依赖）。

对拍由 `tests/test_memory.py` 负责：同一批 query/record 上，本模块与 legacy
`_memory_score()` 的分值必须逐位相等（时间用冻结的 `now` 参数消除漂移）。
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from difflib import SequenceMatcher

VALID_MEMORY_TYPES = {"entity", "semantic", "episodic", "procedural"}
VALID_STATUSES = {"active", "archived", "candidate", "deleted"}

_LATIN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_.:/-]*")
_CJK_SEQUENCE_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")

# 打分权重（legacy models.py:144-151，改这里必须同步改 parity 语料）
WEIGHT_LEXICAL = 0.50
WEIGHT_METADATA = 0.25
WEIGHT_IMPORTANCE = 0.10
WEIGHT_CONFIDENCE = 0.05
WEIGHT_RECENCY = 0.05
WEIGHT_ACCESS = 0.05


def normalize_content(content: str) -> str:
    """NFKC + 空白折叠（legacy models.py:20-23）。"""

    normalized = unicodedata.normalize("NFKC", str(content))
    return re.sub(r"\s+", " ", normalized).strip()


def content_hash(content: str) -> str:
    normalized = normalize_content(content).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tokenize_text(text: str) -> set[str]:
    """拉丁词 + CJK 单字/二元组（legacy models.py:31-44）。"""

    normalized = normalize_content(text).lower()
    tokens = set(_LATIN_TOKEN_RE.findall(normalized))
    for sequence in _CJK_SEQUENCE_RE.findall(normalized):
        tokens.add(sequence)
        if len(sequence) == 1:
            continue
        for index in range(len(sequence) - 1):
            tokens.add(sequence[index : index + 2])
    return {token for token in tokens if token}


def similarity_score(left: str, right: str) -> float:
    """词集合 Jaccard×0.65 + 序列相似度×0.35（legacy models.py:47-66）。"""

    left_normalized = normalize_content(left).lower()
    right_normalized = normalize_content(right).lower()
    if not left_normalized or not right_normalized:
        return 0.0
    left_tokens = tokenize_text(left_normalized)
    right_tokens = tokenize_text(right_normalized)
    union = left_tokens | right_tokens
    token_similarity = len(left_tokens & right_tokens) / len(union) if union else 0.0
    sequence_similarity = SequenceMatcher(None, left_normalized, right_normalized).ratio()
    return min(1.0, token_similarity * 0.65 + sequence_similarity * 0.35)


def keyword_score(query: str, query_tokens: set[str], content: str) -> float:
    if not query_tokens:
        return 0.0
    content_lower = normalize_content(content).lower()
    query_lower = normalize_content(query).lower()
    phrase_match = 1.0 if query_lower and query_lower in content_lower else 0.0
    content_tokens = tokenize_text(content)
    overlap = len(query_tokens & content_tokens) / len(query_tokens)
    return min(1.0, phrase_match * 0.35 + overlap * 0.65)


def metadata_score(query: str, query_tokens: set[str], memory: dict) -> float:
    query_lower = normalize_content(query).lower()
    entity_values = {
        str(memory.get("entity_type", "")).lower(),
        str(memory.get("entity_key", "")).lower(),
        str(memory.get("entity_value", "")).lower(),
    }
    entity_values.discard("")
    entity_match = (
        1.0
        if any(value in query_lower or value in query_tokens for value in entity_values)
        else 0.0
    )
    tags = {str(tag).lower() for tag in memory.get("tags", []) if str(tag).strip()}
    tag_match = (
        1.0 if any(tag in query_lower or tag in query_tokens for tag in tags) else 0.0
    )
    category = str(memory.get("category", "")).lower()
    category_match = (
        1.0 if category and (category in query_lower or category in query_tokens) else 0.0
    )
    return min(1.0, entity_match * 0.6 + tag_match * 0.3 + category_match * 0.1)


def recency_score(timestamp: float, *, now: float) -> float:
    """指数衰减，半衰期 30 天。

    常量沿用 legacy 的 `2.718281828`（models.py:118）而不是 `math.e`：两者在
    第 12 位有效数字上不同，parity 测试要求逐位相等。
    """

    if timestamp <= 0:
        return 0.0
    age_days = max(0.0, (now - timestamp) / 86400)
    return max(0.0, min(1.0, 2.718281828 ** (-age_days / 30)))


def access_score(access_count: int) -> float:
    if access_count <= 0:
        return 0.0
    return min(1.0, math.log1p(access_count) / 5)


def memory_score(
    query: str,
    memory: dict,
    *,
    now: float,
) -> tuple[float, float]:
    """返回 (综合分, 词法+元数据命中分)；全不命中时两者都为 0（legacy 同）。"""

    query_tokens = tokenize_text(query)
    lexical = keyword_score(query, query_tokens, memory.get("content", ""))
    metadata = metadata_score(query, query_tokens, memory)
    if lexical == 0.0 and metadata == 0.0:
        return 0.0, 0.0

    importance = max(0.0, min(1.0, (int(memory.get("importance", 3)) - 1) / 4))
    confidence = max(0.0, min(1.0, float(memory.get("confidence", 0.8))))
    recency = recency_score(
        float(memory.get("updated_at") or memory.get("created_at") or 0.0),
        now=now,
    )
    access = access_score(int(memory.get("access_count", 0)))

    score = (
        lexical * WEIGHT_LEXICAL
        + metadata * WEIGHT_METADATA
        + importance * WEIGHT_IMPORTANCE
        + confidence * WEIGHT_CONFIDENCE
        + recency * WEIGHT_RECENCY
        + access * WEIGHT_ACCESS
    )
    return score, lexical + metadata


__all__ = [
    "VALID_MEMORY_TYPES",
    "VALID_STATUSES",
    "access_score",
    "content_hash",
    "keyword_score",
    "memory_score",
    "metadata_score",
    "normalize_content",
    "recency_score",
    "similarity_score",
    "tokenize_text",
]
