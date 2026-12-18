# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_hosted_connectors.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : GitHub/GitLab 托管元数据与连接器注册表测试（respx mock）
"""

from __future__ import annotations

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.models.code import RepoRef
from logagent.repos.generic_git import GenericGitConnector
from logagent.repos.github import GitHubConnector
from logagent.repos.gitlab import GitLabConnector
from logagent.repos.registry import (
    RepoConnectorRegistry,
    build_connector_registry,
)


def test_github_hosted_meta_and_failure_degrade(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "ghp_secret_token_value")
    settings = Settings(_env_file=None)
    connector = GitHubConnector(settings)
    ref = RepoRef(
        id="r1",
        tenant_id="t1",
        name="acme/demo",
        provider="github",
        url="https://github.com/acme/demo.git",
        credential_env="GH_TOKEN",
    )
    payload = [
        {
            "number": 42,
            "title": "Fix timeout",
            "html_url": "https://github.com/acme/demo/pull/42",
            "user": {"login": "alice"},
            "merged_at": "2026-12-14T01:02:03Z",
        }
    ]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(
            "https://api.github.com/repos/acme/demo/commits/abc1234/pulls"
        ).mock(return_value=httpx.Response(200, json=payload))
        meta = connector.hosted_meta(ref, "abc1234")
        assert route.called
        assert (
            route.calls[0].request.headers["Authorization"]
            == "Bearer ghp_secret_token_value"
        )
        assert (
            route.calls[0].request.headers["X-GitHub-Api-Version"]
            == "2022-11-28"
        )
    assert meta is not None
    assert meta.provider == "github"
    assert meta.pull_requests[0].number == 42
    assert meta.pull_requests[0].author == "alice"
    assert meta.pull_requests[0].merged_at is not None

    with respx.mock:
        respx.get(
            "https://api.github.com/repos/acme/demo/commits/abc1234/pulls"
        ).mock(return_value=httpx.Response(500, text="boom"))
        assert connector.hosted_meta(ref, "abc1234") is None


def test_gitlab_hosted_meta_and_registry(monkeypatch):
    monkeypatch.setenv("GL_TOKEN", "glpat-secret")
    settings = Settings(_env_file=None)
    connector = GitLabConnector(settings)
    ref = RepoRef(
        id="r1",
        tenant_id="t1",
        name="pay/payment-api",
        provider="gitlab",
        url="https://gitlab.com/pay/payment-api.git",
        credential_env="GL_TOKEN",
    )
    with respx.mock:
        route = respx.get(
            "https://gitlab.com/api/v4/projects/pay%2Fpayment-api/"
            "repository/commits/abc1234/merge_requests"
        ).mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "iid": 7,
                        "title": "Release",
                        "web_url": (
                            "https://gitlab.com/pay/payment-api/-/merge_requests/7"
                        ),
                        "author": {"username": "bob"},
                        "merged_at": "2026-12-14T00:00:00Z",
                    }
                ],
            )
        )
        meta = connector.hosted_meta(ref, "abc1234")
        assert route.called
        assert (
            route.calls[0].request.headers["PRIVATE-TOKEN"] == "glpat-secret"
        )
    assert meta is not None
    assert meta.provider == "gitlab"
    assert meta.pull_requests[0].number == 7
    assert meta.pull_requests[0].author == "bob"

    registry = build_connector_registry(settings)
    assert isinstance(registry.for_repo(ref), GitLabConnector)
    assert isinstance(registry.get("generic"), GenericGitConnector)
    assert registry.providers() == ["generic", "github", "gitlab"]
    with pytest.raises(ValueError):
        registry.get("bitbucket")
    duplicate = RepoConnectorRegistry()
    duplicate.register(connector)
    with pytest.raises(ValueError):
        duplicate.register(connector)
