# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_code_search.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码检索测试：部署范围解析、prod 优先去重、降级语义与 SQLite 实现
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from logagent.models.code import CodeSearchResult
from logagent.repos.indexer.search import (
    MAX_SEARCH_LIMIT,
    SqliteCodeSearch,
    build_code_search,
    resolve_deploy_scope,
)
from logagent.storage.models import CodeChunk, Repo, RepoCommit, Service

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _setup(session):
    # 两个租户各有一个 repo；t1 的 repo 有 prod/staging/未部署 三个 commit
    r1 = Repo(
        tenant_id="t1",
        name="acme/demo",
        provider="generic",
        url="https://git.example/demo.git",
    )
    r2 = Repo(
        tenant_id="t2",
        name="acme/demo",
        provider="generic",
        url="https://git.example/demo.git",
    )
    session.add_all([r1, r2])
    session.flush()
    commits = {}
    for env, sha in [
        ("prod", "a" * 40),
        ("staging", "b" * 40),
        ("orphan", "c" * 40),
    ]:
        session.add(
            RepoCommit(
                tenant_id="t1",
                repo_id=r1.id,
                commit=sha,
                status="ready",
                indexed_at=NOW - timedelta(hours=1),
            )
        )
        commits[env] = sha
    session.add(
        RepoCommit(
            tenant_id="t2",
            repo_id=r2.id,
            commit="d" * 40,
            status="ready",
            indexed_at=NOW - timedelta(hours=1),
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
                "deploys": {
                    "prod": {"commit": "a" * 40, "by": "ci"},
                    "staging": {"commit": "b" * 40, "by": "ci"},
                },
            },
        )
    )
    session.add_all(
        [
            CodeChunk(
                tenant_id="t1",
                repo_id=r1.id,
                commit="a" * 40,
                path="src/pay.py",
                symbol="src.pay.charge",
                language="python",
                start_line=1,
                end_line=3,
                chunk_kind="symbol",
                content="def charge():\n    raise TimeoutError('bank timeout')\n",
            ),
            CodeChunk(
                tenant_id="t1",
                repo_id=r1.id,
                commit="b" * 40,
                path="src/pay.py",
                symbol="src.pay.charge",
                language="python",
                start_line=1,
                end_line=3,
                chunk_kind="symbol",
                content=(
                    "def charge():\n"
                    "    raise TimeoutError('old bank timeout')\n"
                ),
            ),
            CodeChunk(
                tenant_id="t1",
                repo_id=r1.id,
                commit="c" * 40,
                path="src/pay.py",
                symbol="src.pay.charge",
                language="python",
                start_line=1,
                end_line=3,
                chunk_kind="symbol",
                content=(
                    "def charge():\n"
                    "    raise TimeoutError('orphan bank timeout')\n"
                ),
            ),
            CodeChunk(
                tenant_id="t1",
                repo_id=r1.id,
                commit="a" * 40,
                path="src/retry.py",
                symbol="src.retry.backoff",
                language="python",
                start_line=1,
                end_line=2,
                chunk_kind="symbol",
                content=(
                    "def backoff():\n"
                    "    bank timeout retry bank timeout\n"
                ),
            ),
            CodeChunk(
                tenant_id="t2",
                repo_id=r2.id,
                commit="d" * 40,
                path="src/other.py",
                symbol="src.other.x",
                language="python",
                start_line=1,
                end_line=2,
                chunk_kind="symbol",
                content="bank timeout secret tenant",
            ),
        ]
    )
    session.commit()
    return r1, r2, commits


def test_default_scope_uses_deploys_and_prefers_prod(session_factory):
    with session_factory() as session:
        r1, _r2, _commits = _setup(session)
        search = SqliteCodeSearch(session)
        result = search.search("t1", "bank timeout", limit=10)
        assert result.degraded is False
        assert set(result.scoped_commits) == {"a" * 40, "b" * 40}
        payloads = [c.content for c in result.hits]
        assert any(
            "old" not in p and "raise TimeoutError" in p for p in payloads
        )
        assert all("old bank timeout" not in p for p in payloads)
        assert all("orphan" not in p for p in payloads)
        assert all("secret tenant" not in p for p in payloads)
        assert result.hits[0].path == "src/retry.py"
        assert len(result.hits) == 2

        scope = resolve_deploy_scope(session, "t1")
        assert scope == [
            (r1.id, "a" * 40, "prod"),
            (r1.id, "b" * 40, "staging"),
        ]


def test_no_deploys_returns_degraded_without_head_fallback(
    session_factory,
):
    with session_factory() as session:
        _r1, _r2, _commits = _setup(session)
        session.query(Service).delete()
        session.commit()
        result = SqliteCodeSearch(session).search("t1", "timeout")
        assert result == CodeSearchResult(
            hits=[],
            degraded=True,
            reason="no_catalog_deploys",
            scoped_commits=[],
        )
        session.add(
            Service(
                tenant_id="t1",
                name="x",
                is_active=True,
                entry={
                    "service": "x",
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
                    "deploys": {"prod": {"commit": "f" * 40, "by": "ci"}},
                },
            )
        )
        session.commit()
        result = SqliteCodeSearch(session).search("t1", "timeout")
        assert result.degraded is True
        assert result.reason == "no_indexed_deploy_commits"


def test_explicit_repo_commit_overrides_deploy_scope_and_tenant_isolated(
    session_factory,
):
    with session_factory() as session:
        r1, r2, _commits = _setup(session)
        search = SqliteCodeSearch(session)
        orphan = search.search(
            "t1", "timeout", repo_id=r1.id, commit="c" * 40
        )
        assert [h.commit for h in orphan.hits] == ["c" * 40]
        assert all(h.repo_id == r1.id for h in orphan.hits)
        other = search.search(
            "t1", "secret", repo_id=r2.id, commit="d" * 40
        )
        assert other.hits == []
        all_repo = search.search("t1", "timeout", repo_id=r1.id)
        assert {h.commit for h in all_repo.hits} == {
            "a" * 40,
            "b" * 40,
            "c" * 40,
        }
        short = search.search(
            "t1", "timeout", repo_id=r1.id, commit="a" * 8
        )
        assert {h.commit for h in short.hits} == {"a" * 40}


def test_query_validation_filters_and_limit(session_factory):
    with session_factory() as session:
        _r1, _r2, _commits = _setup(session)
        search = SqliteCodeSearch(session)
        with pytest.raises(ValueError):
            search.search("t1", "   ")
        with pytest.raises(ValueError):
            search.search("t1", "timeout", commit="a" * 40)
        assert search.search("t1", "timeout", language="go").hits == []
        assert search.search("t1", "timeout", language="python").hits
        assert search.search("t1", "100%_timeout").hits == []
        capped = search.search("t1", "timeout", limit=999)
        assert len(capped.hits) <= MAX_SEARCH_LIMIT


def test_missing_repo_ready_commits_degrades(session_factory):
    with session_factory() as session:
        r1, _r2, _commits = _setup(session)
        session.query(RepoCommit).filter_by(repo_id=r1.id).update(
            {"status": "failed"}
        )
        session.commit()
        result = SqliteCodeSearch(session).search(
            "t1", "timeout", repo_id=r1.id
        )
        assert result.degraded is True
        assert result.reason == "no_indexed_commits"


def test_build_code_search_selects_by_dialect(session_factory):
    with session_factory() as session:
        assert isinstance(build_code_search(session), SqliteCodeSearch)
