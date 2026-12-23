# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/vector.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 代码向量检索：Postgres pgvector 余弦查询与 SQLite 内存余弦实现
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from logagent.repos.indexer.search import (
    ScopeEntry,
    _scope_filter,
    _scope_priority,
)
from logagent.storage.models import CodeChunk, CodeEmbedding


def cosine_similarity(
    a: Sequence[float], b: Sequence[float]
) -> float:
    """计算两个向量的余弦相似度；维度不一致或零向量返回 0.0。"""
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for left, right in zip(a, b, strict=True):
        dot += left * right
        norm_a += left * left
        norm_b += right * right
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    value = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    return value if math.isfinite(value) else 0.0


def _vector_literal(vector: Sequence[float]) -> str:
    """把浮点向量格式化为 pgvector 字面量 `[v1,v2,...]`。"""
    return "[" + ",".join(f"{float(item):.9g}" for item in vector) + "]"


class VectorSearcher(Protocol):
    backend: str

    def search(
        self,
        *,
        tenant_id: str,
        query_vector: list[float],
        model: str,
        scope: list[ScopeEntry],
        language: str | None,
        limit: int,
    ) -> list[tuple[CodeChunk, float]]: ...


class SqliteVectorSearch:
    """SQLite 测试路径：载入作用域内向量并做 Python 余弦计算。"""

    backend = "sqlite"

    def __init__(self, db: Session) -> None:
        self.db = db

    def search(
        self,
        *,
        tenant_id: str,
        query_vector: list[float],
        model: str,
        scope: list[ScopeEntry],
        language: str | None,
        limit: int,
    ) -> list[tuple[CodeChunk, float]]:
        """在作用域内加载匹配模型的向量，用 Python 计算余弦并排序截断。"""
        if not scope or not query_vector or limit < 1:
            return []
        query = (
            self.db.query(CodeChunk, CodeEmbedding)
            .join(CodeEmbedding, CodeEmbedding.chunk_id == CodeChunk.id)
            .filter(
                CodeEmbedding.tenant_id == tenant_id,
                CodeChunk.tenant_id == tenant_id,
                CodeEmbedding.model == model,
                CodeEmbedding.dimensions == len(query_vector),
                _scope_filter(scope),
            )
        )
        if language:
            query = query.filter(CodeChunk.language == language)
        priorities = _scope_priority(scope)
        scored: list[tuple[CodeChunk, float]] = []
        for chunk, embedding in query.all():
            score = cosine_similarity(query_vector, embedding.embedding or [])
            scored.append((chunk, score))
        scored.sort(
            key=lambda item: (
                priorities.get(
                    (item[0].repo_id, item[0].commit), (1, "")
                ),
                -item[1],
                item[0].path,
                item[0].start_line,
            )
        )
        return scored[: limit]


class PostgresVectorSearch:
    """Postgres 路径：pgvector ``<=>`` 余弦距离精确检索。"""

    backend = "postgres"

    def __init__(self, db: Session) -> None:
        self.db = db

    def search(
        self,
        *,
        tenant_id: str,
        query_vector: list[float],
        model: str,
        scope: list[ScopeEntry],
        language: str | None,
        limit: int,
    ) -> list[tuple[CodeChunk, float]]:
        """用 pgvector 余弦距离算子查询 Top-K 向量并补齐对应代码块。"""
        if not scope or not query_vector or limit < 1:
            return []
        params: dict[str, object] = {
            "qvec": _vector_literal(query_vector),
            "tenant_id": tenant_id,
            "model": model,
            "dimensions": len(query_vector),
            "limit": limit,
        }
        scope_clauses: list[str] = []
        for index, (repo_id, commit, _env) in enumerate(scope):
            scope_clauses.append(
                f"(c.repo_id = :repo_{index} AND c.commit = :commit_{index})"
            )
            params[f"repo_{index}"] = repo_id
            params[f"commit_{index}"] = commit
        sql = (
            "SELECT e.chunk_id AS chunk_id, "
            "1 - (e.embedding <=> CAST(:qvec AS vector)) AS score "
            "FROM code_embeddings e "
            "JOIN code_chunks c ON c.id = e.chunk_id "
            "WHERE e.tenant_id = :tenant_id "
            "AND c.tenant_id = :tenant_id "
            "AND e.model = :model "
            "AND e.dimensions = :dimensions "
            f"AND ({' OR '.join(scope_clauses)}) "
        )
        if language:
            sql += "AND c.language = :language "
            params["language"] = language
        sql += (
            "ORDER BY e.embedding <=> CAST(:qvec AS vector) "
            "LIMIT :limit"
        )
        rows = self.db.execute(text(sql), params).all()
        if not rows:
            return []
        chunk_ids = [row.chunk_id for row in rows]
        chunks = (
            self.db.query(CodeChunk)
            .filter(
                CodeChunk.tenant_id == tenant_id,
                CodeChunk.id.in_(chunk_ids),
            )
            .all()
        )
        by_id = {chunk.id: chunk for chunk in chunks}
        result: list[tuple[CodeChunk, float]] = []
        for row in rows:
            chunk = by_id.get(row.chunk_id)
            if chunk is None:
                continue
            result.append((chunk, float(row.score or 0.0)))
        return result


def build_vector_search(db: Session) -> VectorSearcher:
    """按数据库方言选择 pgvector 或 SQLite 内存向量检索实现。"""
    if db.get_bind().dialect.name == "postgresql":
        return PostgresVectorSearch(db)
    return SqliteVectorSearch(db)


__all__ = [
    "PostgresVectorSearch",
    "SqliteVectorSearch",
    "VectorSearcher",
    "build_vector_search",
    "cosine_similarity",
]
