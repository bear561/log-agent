# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/services.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : 知识服务容器：聚合 Runbook 与 Case Memory 检索及依赖构建
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.knowledge.cases import search_cases
from logagent.knowledge.models import CaseHit, RunbookHit
from logagent.knowledge.runbooks import RunbookStore
from logagent.repos.indexer.embedder import (
    EmbeddingProvider,
    build_embedding_provider,
)

SessionScopeFactory = Callable[[], AbstractContextManager[Session]]


class KnowledgeServices:
    def __init__(
        self,
        settings: Settings,
        session_scope: SessionScopeFactory,
        *,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.settings = settings
        self.session_scope = session_scope
        self.embedder = (
            embedder
            if embedder is not None
            else build_embedding_provider(settings)
        )
        self.runbook_store = RunbookStore(
            settings, embedder=self.embedder
        )

    def _limit(self, limit: int | None) -> int:
        """解析并收敛返回条数上限：默认取配置值，范围 1~10。"""
        value = (
            limit
            if limit is not None
            else self.settings.knowledge_top_k
        )
        return max(1, min(int(value), 10))

    def search_runbooks(
        self,
        tenant_id: str,
        query: str,
        *,
        service: str | None = None,
        limit: int | None = None,
    ) -> list[RunbookHit]:
        """检索租户 Runbook，返回按分数排序的片段命中。"""
        return self.runbook_store.search(
            tenant_id,
            query,
            service=service,
            limit=self._limit(limit),
        )

    def search_cases(
        self,
        tenant_id: str,
        query: str,
        *,
        service: str | None = None,
        limit: int | None = None,
    ) -> list[CaseHit]:
        """在独立会话中检索租户历史案例并返回相似事故。"""
        with self.session_scope() as session:
            return search_cases(
                session,
                self.settings,
                tenant_id=tenant_id,
                query=query,
                service=service,
                limit=self._limit(limit),
                embedder=self.embedder,
            )


def build_knowledge_services(
    settings: Settings,
    *,
    session_scope_factory: SessionScopeFactory | None = None,
    embedder: EmbeddingProvider | None = None,
) -> KnowledgeServices:
    """构建知识服务容器；默认使用数据库 session_scope 与配置的 embedder。"""
    if session_scope_factory is None:
        from logagent.storage.db import session_scope

        session_scope_factory = session_scope
    return KnowledgeServices(
        settings,
        session_scope_factory,
        embedder=embedder,
    )


__all__ = [
    "KnowledgeServices",
    "SessionScopeFactory",
    "build_knowledge_services",
]
