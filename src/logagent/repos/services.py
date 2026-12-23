# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/services.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码情报运行时服务容器：会话作用域、连接器注册表与异步索引任务投递
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager

from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.models.code import RepoRef
from logagent.repos.base import RepoConnector
from logagent.repos.registry import (
    RepoConnectorRegistry,
    build_connector_registry,
)
from logagent.storage.models import Repo

IndexEnqueuer = Callable[[str, str, str], Awaitable[None]]
SessionScopeFactory = Callable[[], AbstractContextManager[Session]]


class CodeServices:
    """代码工具共享的依赖容器。"""

    def __init__(
        self,
        *,
        settings: Settings,
        session_scope: SessionScopeFactory,
        connectors: RepoConnectorRegistry | None = None,
        enqueue_index: IndexEnqueuer | None = None,
    ) -> None:
        self.settings = settings
        self.session_scope = session_scope
        self.connectors = connectors or build_connector_registry(settings)
        self.enqueue_index: IndexEnqueuer = (
            enqueue_index or self._default_enqueue
        )

    async def _default_enqueue(
        self, tenant_id: str, repo_id: str, commit: str
    ) -> None:
        """默认实现：通过 Arq 投递 index_repo_commit 任务（同 commit 幂等）。"""
        from logagent.api.queue import enqueue_job
        from logagent.repos.indexer.pipeline import index_job_id

        await enqueue_job(
            "index_repo_commit",
            tenant_id,
            repo_id,
            commit,
            job_id=index_job_id(repo_id, commit),
        )

    async def enqueue(
        self, tenant_id: str, repo_id: str, commit: str
    ) -> None:
        await self.enqueue_index(tenant_id, repo_id, commit)

    def repo_ref(self, repo: Repo) -> RepoRef:
        """把仓库 ORM 行转换为连接器与索引器使用的 RepoRef。"""
        return RepoRef(
            id=repo.id,
            tenant_id=repo.tenant_id,
            name=repo.name,
            provider=repo.provider,  # type: ignore[arg-type]
            url=repo.url,
            credential_env=repo.credential_env,
            path_prefix=repo.path_prefix,
            default_language=repo.default_language,
        )

    def connector_for(self, repo: Repo) -> RepoConnector:
        return self.connectors.for_repo(self.repo_ref(repo))


def build_code_services(
    settings: Settings,
    *,
    session_scope_factory: SessionScopeFactory | None = None,
    enqueue_index: IndexEnqueuer | None = None,
    connectors: RepoConnectorRegistry | None = None,
) -> CodeServices:
    """构建代码情报服务容器；默认使用数据库 session_scope 与 Arq 入队。"""
    if session_scope_factory is None:
        from logagent.storage.db import session_scope

        session_scope_factory = session_scope
    return CodeServices(
        settings=settings,
        session_scope=session_scope_factory,
        connectors=connectors,
        enqueue_index=enqueue_index,
    )


__all__ = [
    "CodeServices",
    "IndexEnqueuer",
    "SessionScopeFactory",
    "build_code_services",
]
