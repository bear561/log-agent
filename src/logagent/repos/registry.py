# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/registry.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 仓库连接器注册表：按 provider 注册、查找与按仓库解析
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.models.code import RepoRef
from logagent.repos.base import RepoConnector
from logagent.repos.generic_git import GenericGitConnector
from logagent.repos.github import GitHubConnector
from logagent.repos.gitlab import GitLabConnector


class RepoConnectorRegistry:
    """保存各代码托管 provider 的连接器实现。"""

    def __init__(
        self, connectors: dict[str, RepoConnector] | None = None
    ) -> None:
        self._connectors: dict[str, RepoConnector] = {}
        for connector in (connectors or {}).values():
            self.register(connector)

    def register(self, connector: RepoConnector) -> None:
        """注册连接器；重复的 provider 直接报错。"""
        provider = connector.provider
        if provider in self._connectors:
            raise ValueError(f"仓库连接器 '{provider}' 已注册")
        self._connectors[provider] = connector

    def get(self, provider: str) -> RepoConnector:
        """按 provider 取连接器，未知 provider 时报错并列出可用项。"""
        connector = self._connectors.get(provider)
        if connector is None:
            available = ", ".join(sorted(self._connectors)) or "<空>"
            raise ValueError(
                f"未知仓库 provider '{provider}'，可用: {available}"
            )
        return connector

    def for_repo(self, repo: RepoRef) -> RepoConnector:
        """按仓库声明的 provider 选择连接器。"""
        return self.get(repo.provider)

    def providers(self) -> list[str]:
        """返回已注册的 provider 名称（排序）。"""
        return sorted(self._connectors)


def build_connector_registry(settings: Settings) -> RepoConnectorRegistry:
    """构建默认连接器注册表：generic / github / gitlab。"""
    return RepoConnectorRegistry(
        {
            "generic": GenericGitConnector(settings),
            "github": GitHubConnector(settings),
            "gitlab": GitLabConnector(settings),
        }
    )


__all__ = [
    "RepoConnectorRegistry",
    "build_connector_registry",
]
