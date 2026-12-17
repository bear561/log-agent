# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/__init__.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码仓库包入口：连接器契约、异常与通用 Git 实现
"""

from logagent.repos.base import (
    CommitNotFound,
    FileNotFoundInRepo,
    GitCommandError,
    InvalidRepoPath,
    RepoConnector,
    RepoError,
    scrub_secrets,
    scrub_token_variants,
    validate_repo_path,
)
from logagent.repos.generic_git import GenericGitConnector
from logagent.repos.github import GitHubConnector
from logagent.repos.gitlab import GitLabConnector
from logagent.repos.registry import (
    RepoConnectorRegistry,
    build_connector_registry,
)

__all__ = [
    "CommitNotFound",
    "FileNotFoundInRepo",
    "GenericGitConnector",
    "GitCommandError",
    "GitHubConnector",
    "GitLabConnector",
    "InvalidRepoPath",
    "RepoConnector",
    "RepoConnectorRegistry",
    "RepoError",
    "build_connector_registry",
    "scrub_secrets",
    "scrub_token_variants",
    "validate_repo_path",
]
