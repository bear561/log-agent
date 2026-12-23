# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/queue.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : API 侧共享 Arq 连接池与任务投递
"""

from __future__ import annotations

import asyncio
from typing import Any

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from logagent.config import get_settings

_pool: ArqRedis | None = None
_lock = asyncio.Lock()


async def get_arq_pool() -> ArqRedis:
    """懒加载并复用进程内共享的 Arq Redis 连接池。"""
    global _pool
    async with _lock:
        if _pool is None:
            _pool = await create_pool(
                RedisSettings.from_dsn(get_settings().redis_url)
            )
    return _pool


async def enqueue_job(
    function: str, *args: Any, job_id: str | None = None
) -> None:
    """向 worker 投递任务；提供 job_id 时依赖 Arq 去重实现幂等。"""
    pool = await get_arq_pool()
    if job_id:
        await pool.enqueue_job(function, *args, _job_id=job_id)
    else:
        await pool.enqueue_job(function, *args)


async def close_arq_pool() -> None:
    """关闭进程内共享的 Arq 连接池并重置缓存。"""
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None


__all__ = ["close_arq_pool", "enqueue_job", "get_arq_pool"]