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
    pool = await get_arq_pool()
    if job_id:
        await pool.enqueue_job(function, *args, _job_id=job_id)
    else:
        await pool.enqueue_job(function, *args)


async def close_arq_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None


__all__ = ["close_arq_pool", "enqueue_job", "get_arq_pool"]