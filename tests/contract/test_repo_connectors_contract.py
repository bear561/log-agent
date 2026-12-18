# -*- coding: utf-8 -*-
"""
@File    : tests/contract/test_repo_connectors_contract.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 仓库连接器契约测试：三种实现共用同一套只读行为断言
"""

from __future__ import annotations

import pytest

from logagent.config import Settings
from logagent.models.code import RepoRef
from logagent.repos.generic_git import GenericGitConnector
from logagent.repos.github import GitHubConnector
from logagent.repos.gitlab import GitLabConnector

CONNECTORS = [
    ("generic", GenericGitConnector, "generic"),
    ("github", GitHubConnector, "github"),
    ("gitlab", GitLabConnector, "gitlab"),
]


@pytest.mark.parametrize("name,cls,provider", CONNECTORS)
def test_connector_contract(
    tmp_path, git_repo_factory, name, cls, provider
):
    repo_dir, shas = git_repo_factory(
        [
            {"src/main.py": "def hello():\n    return 'v1'\n"},
            {
                "src/main.py": "def hello():\n    return 'v2'\n",
                "src/extra.py": "def hello_extra():\n    return 2\n",
            },
        ]
    )
    ref = RepoRef(
        id=f"repo-{name}",
        tenant_id="t1",
        name="acme/demo",
        provider=provider,
        url=repo_dir.as_uri(),
    )
    connector = cls(
        Settings(
            _env_file=None,
            repo_cache_dir=str(tmp_path / "cache"),
            git_timeout_seconds=20,
        )
    )
    caps = connector.capabilities()
    assert caps.fetch and caps.read and caps.blame
    assert caps.log and caps.diff and caps.grep
    assert caps.hosted_meta is (provider != "generic")

    connector.ensure_commit(ref, shas[1])
    assert connector.resolve_commit(ref, shas[1][:7]) == shas[1]
    assert connector.read_file(ref, shas[1], "src/main.py", 1, 2) == (
        "def hello():\n    return 'v2'"
    )
    paths = [e.path for e in connector.list_tree(ref, shas[1])]
    assert paths == ["src/extra.py", "src/main.py"]
    assert [c.sha for c in connector.log(ref, shas[1])] == [shas[1], shas[0]]
    assert {d.path for d in connector.diff(ref, shas[0], shas[1])} == {
        "src/extra.py",
        "src/main.py",
    }
    assert connector.blame(ref, shas[1], "src/main.py", (2, 2))[0].sha == shas[1]
    assert connector.grep(ref, shas[1], "return")[0].path == "src/extra.py"
    if provider == "generic":
        # 通用实现不碰网络；托管变体只断言能力声明，HTTP 交互由 respx 单测覆盖
        assert connector.hosted_meta(ref, shas[1]) is None
