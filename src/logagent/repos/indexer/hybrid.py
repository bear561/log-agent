# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/hybrid.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : RRF 混合代码检索：FTS + 向量融合、可选重排与显式降级回退
"""

from __future__ import annotations

import math
import time

import structlog
from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.llm.redact import redact
from logagent.models.code import CodeSearchResult
from logagent.observability.metrics import (
    CODE_RERANK_REQUESTS,
    CODE_SEARCH_FALLBACK,
    CODE_SEARCH_LATENCY,
)
from logagent.repos.indexer.embedder import EmbeddingProvider
from logagent.repos.indexer.rerank import Reranker
from logagent.repos.indexer.search import (
    ScopeEntry,
    _BaseCodeSearch,
    _dedupe_key,
    _dedupe_ranked,
    _resolve_scope,
    _scope_priority,
    _to_hit,
    _validate_search_args,
)
from logagent.repos.indexer.vector import VectorSearcher
from logagent.storage.models import CodeChunk

logger = structlog.get_logger(__name__)


def rrf_fuse(
    lists: list[list[tuple[CodeChunk, float]]],
    *,
    scope: list[ScopeEntry],
    collapse_commits: bool,
    k: int,
) -> list[tuple[CodeChunk, float]]:
    """对已去重的多路候选做 RRF 融合，同逻辑键保留更高部署优先级。"""
    priorities = _scope_priority(scope)
    scores: dict[tuple[str, ...], float] = {}
    best: dict[
        tuple[str, ...],
        tuple[tuple[tuple[int, str], tuple[str, int]], CodeChunk],
    ] = {}
    for ranked in lists:
        for rank, (chunk, _raw_score) in enumerate(ranked, start=1):
            key = _dedupe_key(
                chunk.repo_id,
                chunk.commit,
                chunk.path,
                chunk.symbol,
                chunk.start_line,
                collapse_commits=collapse_commits,
            )
            scores[key] = scores.get(key, 0.0) + 1.0 / (max(1, k) + rank)
            priority = priorities.get(
                (chunk.repo_id, chunk.commit), (1, "")
            )
            candidate_key = (
                priority,
                (chunk.path, chunk.start_line),
            )
            existing = best.get(key)
            if existing is None or candidate_key < existing[0]:
                best[key] = (candidate_key, chunk)
    fused = [
        (chunk, scores[key]) for key, (_key, chunk) in best.items()
    ]
    fused.sort(
        key=lambda item: (
            priorities.get((item[0].repo_id, item[0].commit), (1, "")),
            -item[1],
            item[0].path,
            item[0].start_line,
        )
    )
    return fused


class HybridCodeSearch:
    """FTS 与向量双路召回，经 RRF 融合后可选重排。"""

    backend = "hybrid"

    def __init__(
        self,
        db: Session,
        *,
        fts: _BaseCodeSearch,
        vector: VectorSearcher,
        embedder: EmbeddingProvider,
        settings: Settings,
        reranker: Reranker | None = None,
    ) -> None:
        self.db = db
        self._fts = fts
        self._vector = vector
        self._embedder = embedder
        self._reranker = reranker
        self._settings = settings

    def search(
        self,
        tenant_id: str,
        query: str,
        *,
        repo_id: str | None = None,
        commit: str | None = None,
        language: str | None = None,
        limit: int = 10,
    ) -> CodeSearchResult:
        """执行混合检索并记录各 backend 的检索延迟。"""
        started = time.perf_counter()
        try:
            return self._search(
                tenant_id,
                query,
                repo_id=repo_id,
                commit=commit,
                language=language,
                limit=limit,
            )
        finally:
            CODE_SEARCH_LATENCY.labels(self.backend).observe(
                time.perf_counter() - started
            )

    def _fallback_to_fts(
        self,
        tenant_id: str,
        query: str,
        *,
        scope: list[ScopeEntry],
        collapse_commits: bool,
        language: str | None,
        limit: int,
        reason: str,
    ) -> CodeSearchResult:
        """向量路不可用时回退到纯 FTS，并标记降级原因。"""
        result = self._fts._result_from_scope(
            tenant_id,
            query,
            scope,
            collapse_commits,
            language,
            limit,
        )
        CODE_SEARCH_FALLBACK.labels(reason).inc()
        return result.model_copy(
            update={"degraded": True, "reason": reason}
        )

    def _embed_query(self, query: str) -> list[float] | None:
        """把查询文本向量化并校验维度/有限性；失败返回 None。"""
        try:
            vectors = self._embedder.embed([query])
            if len(vectors) != 1:
                raise ValueError("embedding count mismatch")
            vector = [float(value) for value in vectors[0]]
            if len(vector) != self._embedder.dimensions:
                raise ValueError("embedding dimension mismatch")
            if not all(math.isfinite(value) for value in vector):
                raise ValueError("embedding contains non-finite value")
            return vector
        except Exception as exc:
            logger.warning(
                "code.search.embedding_failed",
                error_type=type(exc).__name__,
            )
            return None

    def _search(
        self,
        tenant_id: str,
        query: str,
        *,
        repo_id: str | None,
        commit: str | None,
        language: str | None,
        limit: int,
    ) -> CodeSearchResult:
        """FTS 与向量双路召回 → RRF 融合 → 可选重排，任一路失败均显式降级。"""
        stripped, clamped = _validate_search_args(
            query,
            repo_id,
            commit,
            limit,
            max_limit=self._settings.code_search_max_limit,
        )
        scope, collapse_commits, degraded = _resolve_scope(
            self.db, tenant_id, repo_id, commit
        )
        if degraded is not None:
            return degraded

        query_vector = self._embed_query(stripped)
        if query_vector is None:
            return self._fallback_to_fts(
                tenant_id,
                stripped,
                scope=scope,
                collapse_commits=collapse_commits,
                language=language,
                limit=clamped,
                reason="embedding_unavailable",
            )

        candidate_limit = max(
            1, self._settings.code_search_candidate_limit
        )
        try:
            vector_rows = self._vector.search(
                tenant_id=tenant_id,
                query_vector=query_vector,
                model=self._embedder.model,
                scope=scope,
                language=language,
                limit=candidate_limit,
            )
        except Exception as exc:
            logger.warning(
                "code.search.vector_failed",
                error_type=type(exc).__name__,
            )
            return self._fallback_to_fts(
                tenant_id,
                stripped,
                scope=scope,
                collapse_commits=collapse_commits,
                language=language,
                limit=clamped,
                reason="embedding_unavailable",
            )
        if not vector_rows:
            return self._fallback_to_fts(
                tenant_id,
                stripped,
                scope=scope,
                collapse_commits=collapse_commits,
                language=language,
                limit=clamped,
                reason="embeddings_missing",
            )

        fts_rows = self._fts._ranked_chunks(
            tenant_id,
            stripped,
            scope,
            language,
            top_k=candidate_limit,
        )
        fts_ranked = _dedupe_ranked(
            fts_rows,
            scope=scope,
            collapse_commits=collapse_commits,
            limit=None,
        )
        vector_ranked = _dedupe_ranked(
            vector_rows,
            scope=scope,
            collapse_commits=collapse_commits,
            limit=None,
        )
        fused = rrf_fuse(
            [fts_ranked, vector_ranked],
            scope=scope,
            collapse_commits=collapse_commits,
            k=self._settings.code_search_rrf_k,
        )

        rerank_degraded = False
        rerank_reason: str | None = None
        if self._reranker is not None and fused:
            pool_size = min(
                len(fused),
                max(1, self._settings.rerank_max_candidates),
            )
            pool = fused[:pool_size]
            try:
                scores = self._reranker.rerank(
                    stripped,
                    [redact(chunk.content) for chunk, _ in pool],
                )
                if len(scores) != len(pool):
                    raise ValueError("rerank count mismatch")
                if not all(math.isfinite(float(s)) for s in scores):
                    raise ValueError("rerank contains non-finite value")
                ordered = sorted(
                    zip(pool, scores, strict=True),
                    key=lambda pair: -float(pair[1]),
                )
                reranked = [
                    (chunk, float(score))
                    for (chunk, _rrf), score in ordered
                ]
                fused = reranked + fused[pool_size:]
                CODE_RERANK_REQUESTS.labels("applied").inc()
            except Exception as exc:
                logger.warning(
                    "code.search.rerank_failed",
                    error_type=type(exc).__name__,
                )
                rerank_degraded = True
                rerank_reason = "rerank_unavailable"
                CODE_RERANK_REQUESTS.labels("failed").inc()
                CODE_SEARCH_FALLBACK.labels(rerank_reason).inc()

        final = fused[:clamped]
        return CodeSearchResult(
            hits=[_to_hit(chunk, score) for chunk, score in final],
            degraded=rerank_degraded,
            reason=rerank_reason,
            scoped_commits=[sha for _, sha, _ in scope],
        )


__all__ = ["HybridCodeSearch", "rrf_fuse"]
