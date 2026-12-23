# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/scoring.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : 知识检索打分：embedding 余弦优先，失败/未配置回退词项重叠（含中文二元组）
"""

from __future__ import annotations

import math
import re

from logagent.repos.indexer.embedder import EmbeddingProvider
from logagent.repos.indexer.vector import cosine_similarity

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokens(text: str) -> set[str]:
    """分词：英文/数字按词，中文按单字（1 字）或二元组切分。"""
    lowered = (text or "").lower()
    result = set(_ASCII_TOKEN_RE.findall(lowered))
    for sequence in _CJK_RE.findall(lowered):
        if len(sequence) == 1:
            result.add(sequence)
        else:
            for index in range(len(sequence) - 1):
                result.add(sequence[index : index + 2])
    return result


def _vector_scores(
    query: str, texts: list[str], embedder: EmbeddingProvider
) -> list[float] | None:
    """尝试用 embedding 余弦打分；向量异常或不匹配时返回 None 触发词项回退。"""
    try:
        query_vectors = embedder.embed([query])
        if len(query_vectors) != 1:
            return None
        query_vector = [float(item) for item in query_vectors[0]]
        if not query_vector or not any(
            math.isfinite(item) and item != 0.0 for item in query_vector
        ):
            return None
        text_vectors = embedder.embed(texts)
        if len(text_vectors) != len(texts):
            return None
        scores: list[float] = []
        for vector in text_vectors:
            if len(vector) != len(query_vector):
                return None
            scores.append(
                cosine_similarity(
                    query_vector, [float(item) for item in vector]
                )
            )
        return scores
    except Exception:
        return None


def score_texts(
    query: str,
    texts: list[str],
    embedder: EmbeddingProvider | None,
) -> list[float]:
    """对文本列表打分：优先向量相似度，回退为查询词项覆盖率（0~1）。"""
    if not texts:
        return []
    if embedder is not None:
        vector_scores = _vector_scores(query, texts, embedder)
        if vector_scores is not None:
            return vector_scores
    query_tokens = tokens(query)
    if not query_tokens:
        return [0.0] * len(texts)
    divisor = float(len(query_tokens))
    return [
        len(query_tokens & tokens(text)) / divisor for text in texts
    ]


__all__ = ["score_texts", "tokens"]
