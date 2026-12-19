# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_hybrid_search.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P3b 混合检索测试：向量召回、RRF 融合、重排、降级与工具接线
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from logagent.config import Settings
from logagent.repos.indexer.embedder import HashEmbeddingProvider
from logagent.repos.indexer.hybrid import HybridCodeSearch
from logagent.repos.indexer.search import (
    SqliteCodeSearch,
    build_code_search,
)
from logagent.repos.services import CodeServices
from logagent.sources.registry import SourceRegistry
from logagent.storage.models import (
    CodeChunk,
    CodeEmbedding,
    Repo,
    RepoCommit,
    Service,
)
from logagent.tools.base import ToolContext, ToolRegistry
from logagent.tools.code_tools import build_code_tools

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
PROD = "a" * 40
STAGING = "b" * 40
ORPHAN = "c" * 40


class StaticEmbedder:
    model = "test-embed"
    dimensions = 2

    def __init__(self, mapping=None, *, fail=False):
        self.mapping = mapping or {}
        self.fail = fail
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding down")
        return [list(self.mapping.get(text, [0.0, 1.0])) for text in texts]


class StaticReranker:
    def __init__(self, scores=None, *, fail=False):
        self.scores = scores
        self.fail = fail
        self.calls: list[tuple[str, list[str]]] = []

    def rerank(self, query, documents):
        self.calls.append((query, list(documents)))
        if self.fail:
            raise RuntimeError("rerank down")
        if self.scores is not None:
            return list(self.scores)
        return [float(index) for index in range(len(documents))]


def _add_chunk(
    session,
    repo,
    *,
    commit,
    path,
    symbol,
    content,
    language="python",
    start_line=1,
    embedding=None,
    model="test-embed",
    dimensions=2,
):
    chunk = CodeChunk(
        tenant_id=repo.tenant_id,
        repo_id=repo.id,
        commit=commit,
        path=path,
        symbol=symbol,
        language=language,
        start_line=start_line,
        end_line=start_line + 1,
        chunk_kind="symbol",
        content=content,
    )
    session.add(chunk)
    session.flush()
    if embedding is not None:
        session.add(
            CodeEmbedding(
                tenant_id=repo.tenant_id,
                repo_id=repo.id,
                commit=commit,
                chunk_id=chunk.id,
                model=model,
                dimensions=dimensions,
                embedding=embedding,
            )
        )
    return chunk


def _setup(session, *, tenant="t1"):
    repo = Repo(
        tenant_id=tenant,
        name="acme/demo",
        provider="generic",
        url="https://git.example/demo.git",
    )
    other = Repo(
        tenant_id="t2",
        name="acme/demo",
        provider="generic",
        url="https://git.example/demo.git",
    )
    session.add_all([repo, other])
    session.flush()
    for sha in (PROD, STAGING, ORPHAN):
        session.add(
            RepoCommit(
                tenant_id=tenant,
                repo_id=repo.id,
                commit=sha,
                status="ready",
                indexed_at=NOW - timedelta(hours=1),
            )
        )
    session.add(
        RepoCommit(
            tenant_id="t2",
            repo_id=other.id,
            commit="d" * 40,
            status="ready",
            indexed_at=NOW - timedelta(hours=1),
        )
    )
    session.add(
        Service(
            tenant_id=tenant,
            name="payment-api",
            is_active=True,
            entry={
                "service": "payment-api",
                "log_sources": [],
                "owners": [],
                "repos": [
                    {
                        "provider": "generic",
                        "project": "acme/demo",
                        "path_prefix": "",
                        "language": "python",
                    }
                ],
                "deploys": {
                    "prod": {"commit": PROD, "by": "ci"},
                    "staging": {"commit": STAGING, "by": "ci"},
                },
            },
        )
    )
    session.commit()
    return repo, other


def _settings(**over):
    base = Settings(
        _env_file=None,
        repo_cache_dir="./data/repos",
        embedding_provider="hash",
        embedding_dimensions=16,
    )
    return base.model_copy(update=over)


def _hybrid(session, embedder, settings=None, reranker=None):
    resolved = settings or _settings(embedding_provider="hash", embedding_dimensions=2)
    fts = SqliteCodeSearch(session)
    from logagent.repos.indexer.vector import SqliteVectorSearch

    return HybridCodeSearch(
        session,
        fts=fts,
        vector=SqliteVectorSearch(session),
        embedder=embedder,
        settings=resolved,
        reranker=reranker,
    )


def test_build_code_search_default_fts_and_hash_hybrid(session_factory):
    with session_factory() as session:
        default_settings = Settings(_env_file=None)
        assert default_settings.embedding_provider == "none"
        assert isinstance(
            build_code_search(session, settings=default_settings),
            SqliteCodeSearch,
        )
        hybrid = build_code_search(session, settings=_settings())
        assert isinstance(hybrid, HybridCodeSearch)
        assert hybrid.backend == "hybrid"
        injected = StaticEmbedder()
        built = build_code_search(
            session, settings=_settings(), embedder=injected
        )
        assert isinstance(built, HybridCodeSearch)
        assert built._embedder is injected


def test_vector_only_recall_and_scope_isolation(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/semantic.py",
            symbol="src.semantic.target",
            content="def target():\n    return 1\n",
            embedding=[1.0, 0.0],
        )
        _add_chunk(
            session,
            repo,
            commit=ORPHAN,
            path="src/orphan.py",
            symbol="src.orphan.hidden",
            content="def hidden():\n    return 2\n",
            embedding=[1.0, 0.0],
        )
        session.commit()
        embedder = StaticEmbedder({"semantic query": [1.0, 0.0]})
        search = _hybrid(session, embedder)
        result = search.search("t1", "semantic query", limit=10)
        assert result.degraded is False
        assert [hit.path for hit in result.hits] == ["src/semantic.py"]
        assert result.hits[0].commit == PROD
        assert result.hits[0].score == pytest.approx(1 / 61)
        assert set(result.scoped_commits) == {PROD, STAGING}
        assert all("orphan" not in hit.path for hit in result.hits)
        # 跨租户：t2 无目录与索引，直接降级且不泄漏 t1 向量
        other = search.search("t2", "semantic query")
        assert other.hits == [] and other.degraded is True
        assert other.reason == "no_catalog_deploys"


def test_rrf_fusion_prefers_both_lists_and_prod_priority(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    timeout retry timeout\n",
            embedding=[0.8, 0.6],
        )
        _add_chunk(
            session,
            repo,
            commit=STAGING,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    timeout retry\n",
            embedding=[0.8, 0.6],
        )
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/backoff.py",
            symbol="src.backoff.wait",
            content="def wait():\n    return 1\n",
            embedding=[1.0, 0.0],
        )
        session.commit()
        embedder = StaticEmbedder({"timeout": [1.0, 0.0]})
        result = _hybrid(session, embedder).search("t1", "timeout", limit=10)
        assert result.degraded is False
        paths = [hit.path for hit in result.hits]
        assert paths == ["src/pay.py", "src/backoff.py"]
        assert result.hits[0].commit == PROD
        # RRF: pay.py 同时出现在 FTS(rank1) 与向量(rank2)，backoff 仅向量(rank1)
        assert result.hits[0].score == pytest.approx(1 / 61 + 1 / 62)
        assert result.hits[1].score == pytest.approx(1 / 61)
        assert all(hit.commit != STAGING for hit in result.hits)


def test_embedding_unavailable_falls_back_to_fts(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    raise TimeoutError('bank timeout')\n",
            embedding=[1.0, 0.0],
        )
        session.commit()
        embedder = StaticEmbedder(fail=True)
        result = _hybrid(session, embedder).search("t1", "bank timeout")
        assert result.degraded is True
        assert result.reason == "embedding_unavailable"
        assert [hit.path for hit in result.hits] == ["src/pay.py"]
        assert embedder.calls == [["bank timeout"]]


def test_embedding_dimension_mismatch_falls_back(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    raise TimeoutError('bank timeout')\n",
            embedding=[1.0, 0.0],
        )
        session.commit()
        embedder = StaticEmbedder({"bank timeout": [1.0, 0.0]})
        embedder.dimensions = 3
        result = _hybrid(session, embedder).search("t1", "bank timeout")
        assert result.degraded is True
        assert result.reason == "embedding_unavailable"
        assert [hit.path for hit in result.hits] == ["src/pay.py"]


def test_embeddings_missing_falls_back_to_fts(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    raise TimeoutError('bank timeout')\n",
        )
        session.commit()
        result = _hybrid(
            session, StaticEmbedder({"bank timeout": [1.0, 0.0]})
        ).search("t1", "bank timeout")
        assert result.degraded is True
        assert result.reason == "embeddings_missing"
        assert [hit.path for hit in result.hits] == ["src/pay.py"]


def test_scope_degraded_does_not_call_embedder(session_factory):
    with session_factory() as session:
        embedder = StaticEmbedder(fail=True)
        result = _hybrid(session, embedder).search("t1", "anything")
        assert result.degraded is True
        assert result.reason == "no_catalog_deploys"
        assert embedder.calls == []


def test_reranker_reorders_and_failure_keeps_rrf_order(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    timeout retry timeout\n",
            embedding=[1.0, 0.0],
        )
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/backoff.py",
            symbol="src.backoff.wait",
            content="def wait():\n    return 1\n",
            embedding=[0.9, 0.1],
        )
        session.commit()
        embedder = StaticEmbedder({"timeout": [1.0, 0.0]})
        reranker = StaticReranker(scores=[0.1, 0.9])
        result = _hybrid(session, embedder, reranker=reranker).search(
            "t1", "timeout"
        )
        assert result.degraded is False and result.reason is None
        # 融合顺序 pay.py 在前，backoff.py 在后；重排把前者降分、后者提分
        assert [hit.path for hit in result.hits] == [
            "src/backoff.py",
            "src/pay.py",
        ]
        assert [hit.score for hit in result.hits] == [0.9, 0.1]
        assert reranker.calls[0][0] == "timeout"
        assert len(reranker.calls[0][1]) == 2

        failing = StaticReranker(fail=True)
        fallback = _hybrid(
            session, embedder, reranker=failing
        ).search("t1", "timeout")
        assert fallback.degraded is True
        assert fallback.reason == "rerank_unavailable"
        assert [hit.path for hit in fallback.hits] == [
            "src/pay.py",
            "src/backoff.py",
        ]


def test_language_limit_and_wrong_dimension_embeddings(session_factory):
    with session_factory() as session:
        repo, _other = _setup(session, tenant="t1")
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/pay.py",
            symbol="src.pay.charge",
            content="def charge():\n    timeout\n",
            embedding=[1.0, 0.0],
        )
        _add_chunk(
            session,
            repo,
            commit=PROD,
            path="src/wrong_dim.go",
            symbol="src.wrong.handler",
            content="func handler() { timeout }",
            language="go",
            embedding=[1.0, 0.0, 0.0],
            dimensions=3,
        )
        session.commit()
        embedder = StaticEmbedder({"timeout": [1.0, 0.0]})
        search = _hybrid(session, embedder)
        result = search.search("t1", "timeout", language="python", limit=1)
        assert [hit.path for hit in result.hits] == ["src/pay.py"]
        only_wrong_dim = search.search("t1", "timeout", language="go")
        assert only_wrong_dim.degraded is True
        assert only_wrong_dim.reason == "embeddings_missing"
        assert [hit.path for hit in only_wrong_dim.hits] == [
            "src/wrong_dim.go"
        ]


def test_code_search_tool_uses_hybrid_settings(session_scope_factory):
    settings = _settings(
        embedding_provider="hash",
        embedding_model="bge-m3",
        embedding_dimensions=16,
    )
    hasher = HashEmbeddingProvider(model="bge-m3", dimensions=16)
    with session_scope_factory() as session:
        repo = Repo(
            tenant_id="t1",
            name="acme/demo",
            provider="generic",
            url="https://git.example/demo.git",
        )
        session.add(repo)
        session.flush()
        session.add(
            RepoCommit(
                tenant_id="t1",
                repo_id=repo.id,
                commit=PROD,
                status="ready",
                indexed_at=NOW,
            )
        )
        session.add(
            Service(
                tenant_id="t1",
                name="payment-api",
                is_active=True,
                entry={
                    "service": "payment-api",
                    "log_sources": [],
                    "owners": [],
                    "repos": [
                        {
                            "provider": "generic",
                            "project": "acme/demo",
                            "path_prefix": "",
                            "language": "python",
                        }
                    ],
                    "deploys": {"prod": {"commit": PROD, "by": "ci"}},
                },
            )
        )
        content = "def charge():\n    raise TimeoutError('bank gateway timeout')\n"
        chunk = CodeChunk(
            tenant_id="t1",
            repo_id=repo.id,
            commit=PROD,
            path="src/charge.py",
            symbol="src.charge.charge",
            language="python",
            start_line=1,
            end_line=2,
            chunk_kind="symbol",
            content=content,
        )
        session.add(chunk)
        session.flush()
        session.add(
            CodeEmbedding(
                tenant_id="t1",
                repo_id=repo.id,
                commit=PROD,
                chunk_id=chunk.id,
                model="bge-m3",
                dimensions=16,
                embedding=hasher.embed([content])[0],
            )
        )
        session.commit()

    services = CodeServices(
        settings=settings, session_scope=session_scope_factory
    )
    ctx = ToolContext(
        tenant_id="t1",
        registry=SourceRegistry(),
        settings=settings,
        code=services,
    )
    registry = ToolRegistry(build_code_tools())
    result = asyncio.run(
        registry.execute(
            "code_search", {"query": "bank gateway timeout"}, ctx
        )
    )
    assert result.ok and not result.degraded
    assert result.evidence and result.evidence[0].locator == (
        f"acme/demo@{PROD}:src/charge.py:1"
    )
    assert "<untrusted_code_data>" in result.content
