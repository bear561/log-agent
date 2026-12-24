# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_index_pipeline.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 索引管线测试：入库脱敏、幂等归一化、部署豁免保留、失败记录与超时
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from logagent.config import Settings
from logagent.models.code import IndexStatus
from logagent.repos.base import CommitNotFound
from logagent.repos.indexer.pipeline import (
    IndexTimeout,
    RepoIndexer,
    RepoNotFound,
    index_job_id,
)
from logagent.storage.models import (
    CodeChunk,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)


def _settings(tmp_path, **over) -> Settings:
    return Settings(
        _env_file=None,
        repo_cache_dir=str(tmp_path / "cache"),
        git_timeout_seconds=20,
        **over,
    )


def _add_repo(
    session,
    repo_dir,
    *,
    tenant="t1",
    name="acme/demo",
    provider="generic",
    credential_env=None,
    path_prefix="",
):
    row = Repo(
        tenant_id=tenant,
        name=name,
        provider=provider,
        url=repo_dir.as_uri(),
        credential_env=credential_env,
        path_prefix=path_prefix,
    )
    session.add(row)
    session.commit()
    return row


def _fixture_repo(git_repo_factory):
    return git_repo_factory(
        [
            {
                "src/service.py": (
                    "class Charge:\n"
                    "    def pay(self, card):\n"
                    "        # contact a@b.com\n"
                    "        return card\n"
                ),
                "notes.txt": "plain notes about failure\n" * 10,
                "big.bin": "x" * 10,
            }
        ]
    )


def test_index_commit_creates_symbols_chunks_and_redacts(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        row = RepoIndexer(settings).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0][:8]
        )
        assert row.status == IndexStatus.READY.value
        assert row.commit == shas[0]
        assert row.symbol_count >= 2 and row.chunk_count >= 2
        assert row.indexed_at is not None
        symbols = (
            session.query(CodeSymbol).filter_by(repo_id=repo.id).all()
        )
        assert any(s.symbol.endswith("Charge.pay") for s in symbols)
        fallback = (
            session.query(CodeChunk)
            .filter_by(repo_id=repo.id, path="notes.txt")
            .all()
        )
        assert fallback and all(
            c.chunk_kind == "fallback" for c in fallback
        )
        py_chunks = (
            session.query(CodeChunk)
            .filter_by(repo_id=repo.id, path="src/service.py")
            .all()
        )
        assert py_chunks and all(
            c.chunk_kind == "symbol" for c in py_chunks
        )
        assert any("[REDACTED:email]" in c.content for c in py_chunks)
        assert all("a@b.com" not in c.content for c in py_chunks)


def test_reindex_is_idempotent_and_normalizes_short_sha(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        pending = RepoCommit(
            tenant_id="t1",
            repo_id=repo.id,
            commit=shas[0][:8],
            status="pending",
        )
        session.add(pending)
        session.commit()
        indexer = RepoIndexer(settings)
        first = indexer.index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0][:8]
        )
        counts = (first.symbol_count, first.chunk_count)
        indexer.index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert (
            session.query(RepoCommit).filter_by(repo_id=repo.id).count()
            == 1
        )
        row = session.query(RepoCommit).filter_by(repo_id=repo.id).one()
        assert row.commit == shas[0]
        assert (row.symbol_count, row.chunk_count) == counts
        assert (
            session.query(CodeSymbol).filter_by(repo_id=repo.id).count()
            == counts[0]
        )
        assert (
            session.query(CodeChunk).filter_by(repo_id=repo.id).count()
            == counts[1]
        )


def test_retention_exempts_deployed_commits(
    tmp_path, git_repo_factory, session_factory
):
    commits = [{"app.py": f"def f{i}():\n    return {i}\n"} for i in range(7)]
    repo_dir, shas = git_repo_factory(commits)
    settings = _settings(tmp_path, code_index_keep_commits=5)
    ticks = iter(
        datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
        + timedelta(minutes=index)
        for index in range(20)
    )
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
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
                            "url": "https://git.example/demo.git",
                            "path_prefix": "",
                            "language": "python",
                        }
                    ],
                    "deploys": {
                        "prod": {"commit": shas[0][:8], "by": "ci"}
                    },
                },
            )
        )
        session.commit()
        indexer = RepoIndexer(settings, clock=lambda: next(ticks))
        for sha in shas:
            indexer.index(
                session, tenant_id="t1", repo_id=repo.id, commit=sha
            )
        remaining = {
            r.commit
            for r in session.query(RepoCommit).filter_by(repo_id=repo.id)
        }
        assert remaining == {shas[0], *shas[2:]}
        assert len(remaining) == 6
        kept_symbols = {
            s.commit
            for s in session.query(CodeSymbol).filter_by(repo_id=repo.id)
        }
        kept_chunks = {
            c.commit
            for c in session.query(CodeChunk).filter_by(repo_id=repo.id)
        }
        assert kept_symbols == remaining and kept_chunks == remaining


def test_failed_index_records_status_without_token(
    tmp_path, git_repo_factory, session_factory, monkeypatch
):
    repo_dir, _ = _fixture_repo(git_repo_factory)
    monkeypatch.setenv("REPO_TOKEN", "top-secret-value-999")
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir, credential_env="REPO_TOKEN")
        with pytest.raises(CommitNotFound):
            RepoIndexer(settings).index(
                session,
                tenant_id="t1",
                repo_id=repo.id,
                commit="0" * 40,
            )
        row = session.query(RepoCommit).filter_by(repo_id=repo.id).one()
        assert row.status == IndexStatus.FAILED.value
        assert row.error and "top-secret-value-999" not in row.error


def test_cross_tenant_repo_not_found(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir, tenant="t1")
        with pytest.raises(RepoNotFound):
            RepoIndexer(_settings(tmp_path)).index(
                session, tenant_id="t2", repo_id=repo.id, commit=shas[0]
            )
        assert (
            session.query(RepoCommit).filter_by(repo_id=repo.id).count()
            == 0
        )


def test_index_timeout_marks_failed(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    ticks = iter([0.0, 0.0, 999.0, 999.0, 999.0])
    indexer = RepoIndexer(
        _settings(tmp_path, code_index_timeout_seconds=1),
        monotonic=lambda: next(ticks, 999.0),
    )
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        with pytest.raises(IndexTimeout) as exc:
            indexer.index(
                session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
            )
        assert "timeout" in str(exc.value).lower()
        row = session.query(RepoCommit).filter_by(repo_id=repo.id).one()
        assert row.status == "failed"


def test_index_respects_repo_path_prefix(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = git_repo_factory(
        [
            {
                "backend/src/service.py": (
                    "class Order:\n"
                    "    def submit(self, item):\n"
                    "        return item\n"
                ),
                "frontend/app.js": "export function boot() { return 1; }\n",
                "PLAN.md": "# plan\n" * 10,
            }
        ]
    )
    with session_factory() as session:
        repo = _add_repo(session, repo_dir, path_prefix="/backend/")
        row = RepoIndexer(_settings(tmp_path)).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.status == IndexStatus.READY.value
        chunk_paths = {
            c.path
            for c in session.query(CodeChunk).filter_by(repo_id=repo.id)
        }
        symbol_paths = {
            s.path
            for s in session.query(CodeSymbol).filter_by(repo_id=repo.id)
        }
        assert chunk_paths and all(
            path.startswith("backend/") for path in chunk_paths
        )
        assert symbol_paths == {"backend/src/service.py"}


def test_index_job_id_stable():
    assert index_job_id("r1", "abc") == "index:r1:abc"
