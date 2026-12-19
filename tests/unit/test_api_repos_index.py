# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_repos_index.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 仓库与索引 API 测试：注册去重、不泄漏 token、索引入队与状态隔离
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import repos as repos_routes
from logagent.storage.db import get_db
from logagent.storage.models import RepoCommit


@pytest.fixture
def repos_client(session_factory, monkeypatch):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    jobs: list[tuple[str, tuple, str | None]] = []

    async def fake_enqueue(function, *args, job_id=None):
        jobs.append((function, args, job_id))

    monkeypatch.setattr(repos_routes, "enqueue_job", fake_enqueue)
    with TestClient(app) as client:
        client.jobs = jobs  # type: ignore[attr-defined]
        yield client


def test_register_repo_never_returns_token_and_isolates_tenants(
    repos_client, monkeypatch
):
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-should-never-appear")
    headers = {"X-Tenant-Id": "t1"}
    created = repos_client.post(
        "/v1/repos",
        headers=headers,
        json={
            "name": "pay/payment-api",
            "provider": "gitlab",
            "credential_env": "GITLAB_TOKEN",
            "path_prefix": "",
            "default_language": "java",
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["url"] == "https://gitlab.com/pay/payment-api.git"
    assert body["credential_env"] == "GITLAB_TOKEN"
    assert set(body) == {
        "id",
        "name",
        "provider",
        "url",
        "credential_env",
        "path_prefix",
        "default_language",
        "created_at",
        "updated_at",
    }
    assert "glpat-should-never-appear" not in created.text
    dup = repos_client.post(
        "/v1/repos",
        headers=headers,
        json={"name": "pay/payment-api", "provider": "gitlab"},
    )
    assert dup.status_code == 409
    other = repos_client.get(
        "/v1/repos", headers={"X-Tenant-Id": "t2"}
    )
    assert other.json()["repos"] == []
    generic_missing_url = repos_client.post(
        "/v1/repos",
        headers=headers,
        json={"name": "x/y", "provider": "generic"},
    )
    assert generic_missing_url.status_code == 400


def test_index_request_enqueues_and_status_is_tenant_scoped(
    repos_client, session_factory
):
    headers = {"X-Tenant-Id": "t1"}
    repo = repos_client.post(
        "/v1/repos",
        headers=headers,
        json={
            "name": "acme/demo",
            "provider": "generic",
            "url": "https://git.example/demo.git",
        },
    ).json()
    requested = repos_client.post(
        f"/v1/repos/{repo['id']}/index",
        headers=headers,
        json={"commit": "ABCDEF1234"},
    )
    assert requested.status_code == 202
    assert requested.json()["status"] == "pending"
    assert requested.json()["queued"] is True
    jobs = repos_client.jobs  # type: ignore[attr-defined]
    assert jobs and jobs[0][0] == "index_repo_commit"
    assert jobs[0][1][0] == "t1"
    assert jobs[0][2] == f"index:{repo['id']}:abcdef1234"

    with session_factory() as session:
        row = (
            session.query(RepoCommit)
            .filter_by(repo_id=repo["id"])
            .one()
        )
        assert row.commit == "abcdef1234"
        row.commit = "abcdef1234" + "0" * 30
        row.status = "ready"
        row.symbol_count = 3
        row.embedded_count = 2
        session.commit()
    short_status = repos_client.get(
        f"/v1/repos/{repo['id']}/index/ABCDEF1234", headers=headers
    )
    assert short_status.status_code == 200
    assert short_status.json()["status"] == "ready"
    assert short_status.json()["symbol_count"] == 3
    assert short_status.json()["embedded_count"] == 2
    assert (
        repos_client.get(
            f"/v1/repos/{repo['id']}/index/abcdef1234",
            headers={"X-Tenant-Id": "t2"},
        ).status_code
        == 404
    )
    assert (
        repos_client.post(
            f"/v1/repos/{repo['id']}/index",
            headers={"X-Tenant-Id": "t2"},
            json={"commit": "abcdef1234"},
        ).status_code
        == 404
    )
    assert (
        repos_client.get(
            f"/v1/repos/{repo['id']}/index/not-a-commit",
            headers=headers,
        ).status_code
        == 404
    )


def test_reindex_resets_counts_and_enqueue_failure_is_reported(
    repos_client, session_factory, monkeypatch
):
    headers = {"X-Tenant-Id": "t1"}
    repo = repos_client.post(
        "/v1/repos",
        headers=headers,
        json={
            "name": "acme/reset",
            "provider": "generic",
            "url": "https://git.example/reset.git",
        },
    ).json()
    repos_client.post(
        f"/v1/repos/{repo['id']}/index",
        headers=headers,
        json={"commit": "abcdef1234"},
    )
    with session_factory() as session:
        row = (
            session.query(RepoCommit)
            .filter_by(repo_id=repo["id"])
            .one()
        )
        row.status = "ready"
        row.symbol_count = 5
        row.chunk_count = 7
        row.embedded_count = 4
        session.commit()

    async def failing_enqueue(*args, **kwargs):
        raise RuntimeError("queue down")

    monkeypatch.setattr(repos_routes, "enqueue_job", failing_enqueue)
    again = repos_client.post(
        f"/v1/repos/{repo['id']}/index",
        headers=headers,
        json={"commit": "abcdef1234"},
    )
    assert again.status_code == 202
    assert again.json()["queued"] is False
    with session_factory() as session:
        row = (
            session.query(RepoCommit)
            .filter_by(repo_id=repo["id"])
            .one()
        )
        assert row.status == "pending"
        assert row.symbol_count == 0 and row.chunk_count == 0
        assert row.embedded_count == 0
