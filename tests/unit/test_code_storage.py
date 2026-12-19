# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_code_storage.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3a 存储测试：配置默认值、领域模型与代码索引表约束
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from logagent.config import Settings
from logagent.models.code import (
    ChunkHit,
    CodeSearchResult,
    CommitInfo,
    DeployRef,
    FileEntry,
    IndexStatus,
    RepoCapabilities,
    StackFrame,
)
from logagent.storage.models import (
    CodeChunk,
    CodeEmbedding,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)


def test_p3a_settings_defaults(monkeypatch):
    for key in ("REPO_CACHE_DIR", "CATALOG_DIR"):
        monkeypatch.delenv(f"LOGAGENT_{key}", raising=False)
    settings = Settings(_env_file=None)
    assert settings.repo_cache_dir == "./data/repos"
    assert settings.catalog_dir == "./catalog"
    assert settings.code_index_keep_commits == 5
    assert settings.code_index_timeout_seconds == 300
    assert settings.git_timeout_seconds == 60
    assert settings.code_search_max_limit == 10
    assert settings.stacktrace_max_frames == 20


def test_service_and_repo_unique_constraints(session_factory):
    with session_factory() as session:
        session.add(
            Service(tenant_id="t1", name="payment-api", entry={"service": "payment-api"})
        )
        session.add(
            Repo(
                tenant_id="t1",
                name="pay/payment-api",
                provider="gitlab",
                url="https://gitlab.com/pay/payment-api.git",
            )
        )
        session.commit()

    with session_factory() as session:
        session.add(Service(tenant_id="t1", name="payment-api", entry={}))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    with session_factory() as session:
        session.add(
            Repo(
                tenant_id="t1",
                name="pay/payment-api",
                provider="gitlab",
                url="https://gitlab.com/pay/payment-api.git",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_repo_commit_status_and_tenant_scoped_rows(session_factory):
    with session_factory() as session:
        repo = Repo(
            tenant_id="t1",
            name="p/r",
            provider="github",
            url="https://github.com/p/r.git",
        )
        session.add(repo)
        session.flush()
        rc = RepoCommit(
            tenant_id="t1",
            repo_id=repo.id,
            commit="a" * 40,
            status=IndexStatus.PENDING.value,
        )
        session.add(rc)
        session.commit()
        assert rc.status == "pending"
        assert rc.symbol_count == 0
        assert rc.chunk_count == 0
        assert rc.truncated_files == 0

        session.add(
            CodeSymbol(
                tenant_id="t1",
                repo_id=repo.id,
                commit="a" * 40,
                path="p.py",
                symbol="m.f",
                kind="function",
                language="python",
                start_line=1,
                end_line=2,
                signature="def f()",
                doc=None,
            )
        )
        session.add(
            CodeChunk(
                tenant_id="t1",
                repo_id=repo.id,
                commit="a" * 40,
                path="p.py",
                symbol="m.f",
                language="python",
                start_line=1,
                end_line=2,
                chunk_kind="symbol",
                content="def f():\n    pass",
            )
        )
        session.commit()
        assert session.query(CodeSymbol).filter_by(tenant_id="t1").count() == 1
        assert session.query(CodeSymbol).filter_by(tenant_id="t2").count() == 0
        assert session.query(CodeChunk).filter_by(tenant_id="t2").count() == 0


def test_code_domain_models_construct():
    assert RepoCapabilities().hosted_meta is False
    assert RepoCapabilities().grep is True
    commit = CommitInfo(
        sha="a" * 40,
        author="bot",
        authored_at=datetime(2026, 12, 15, tzinfo=UTC),
        message="m",
        parents=[],
    )
    assert commit.pull_requests == []
    assert FileEntry(path="a.py", size=3).path == "a.py"
    frame = StackFrame(
        language="python",
        path_hint="a.py",
        symbol_hint="f",
        line=1,
        column=None,
        raw="x",
    )
    assert frame.language == "python"
    assert DeployRef(service="s", env="prod", commit="a" * 40).env == "prod"
    result = CodeSearchResult(
        hits=[
            ChunkHit(
                id="1",
                repo_id="r",
                commit="a" * 40,
                path="a.py",
                symbol=None,
                language="python",
                start_line=1,
                end_line=2,
                chunk_kind="fallback",
                content="x",
                score=1.0,
            )
        ]
    )
    assert len(result.hits) == 1
    assert result.degraded is False


def test_p3b_settings_defaults(monkeypatch):
    for key in (
        "EMBEDDING_PROVIDER",
        "EMBEDDING_BASE_URL",
        "EMBEDDING_API_KEY",
        "RERANK_BASE_URL",
    ):
        monkeypatch.delenv(f"LOGAGENT_{key}", raising=False)
    settings = Settings(_env_file=None)
    assert settings.embedding_provider == "none"
    assert settings.embedding_base_url is None
    assert settings.embedding_model == "bge-m3"
    assert settings.embedding_dimensions == 1024
    assert settings.embedding_batch_size == 32
    assert settings.embedding_max_chars == 4000
    assert settings.rerank_base_url is None
    assert settings.rerank_max_candidates == 20
    assert settings.code_search_rrf_k == 60
    assert settings.code_search_candidate_limit == 50


def test_code_embedding_roundtrip_and_unique_chunk_model(session_factory):
    with session_factory() as session:
        repo = Repo(
            tenant_id="t1",
            name="p/r",
            provider="generic",
            url="https://git.example/p/r.git",
        )
        session.add(repo)
        session.flush()
        rc = RepoCommit(
            tenant_id="t1", repo_id=repo.id, commit="a" * 40
        )
        chunk = CodeChunk(
            tenant_id="t1",
            repo_id=repo.id,
            commit="a" * 40,
            path="p.py",
            symbol="m.f",
            language="python",
            start_line=1,
            end_line=2,
            chunk_kind="symbol",
            content="def f():\n    pass",
        )
        session.add_all([rc, chunk])
        session.flush()
        session.add(
            CodeEmbedding(
                tenant_id="t1",
                repo_id=repo.id,
                commit="a" * 40,
                chunk_id=chunk.id,
                model="bge-m3",
                dimensions=3,
                embedding=[0.1, 0.25, 0.9],
            )
        )
        session.commit()
        assert rc.embedded_count == 0
        row = session.query(CodeEmbedding).one()
        assert row.embedding == pytest.approx([0.1, 0.25, 0.9])
        assert row.dimensions == 3

        session.add(
            CodeEmbedding(
                tenant_id="t1",
                repo_id=repo.id,
                commit="a" * 40,
                chunk_id=chunk.id,
                model="bge-m3",
                dimensions=3,
                embedding=[0.0, 0.0, 1.0],
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
