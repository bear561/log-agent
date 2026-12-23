# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/indexing.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码索引 worker 任务：按租户/仓库/commit 异步执行索引管线
"""

from __future__ import annotations

import asyncio
from typing import Any

from logagent.config import get_settings
from logagent.repos.indexer.pipeline import RepoIndexer
from logagent.storage.db import session_scope


def _run_index(tenant_id: str, repo_id: str, commit: str) -> None:
    """在独立会话中执行同步索引管线（供工作线程调用）。"""
    settings = get_settings()
    with session_scope() as session:
        RepoIndexer(settings).index(
            session, tenant_id=tenant_id, repo_id=repo_id, commit=commit
        )


async def index_repo_commit(
    ctx: dict[str, Any], tenant_id: str, repo_id: str, commit: str
) -> None:
    """Arq 任务：同步管线放入线程执行；失败已落库 failed 并抛出交 Arq 重试。"""
    await asyncio.to_thread(_run_index, tenant_id, repo_id, commit)


__all__ = ["index_repo_commit"]
