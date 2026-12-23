# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/ratelimit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 进程内租户级令牌桶：突发配额与按分钟补充
"""

from __future__ import annotations

import time
from collections.abc import Callable


class TokenBucket:
    """单桶令牌算法；clock 可注入以便测试。"""

    def __init__(
        self,
        capacity: int,
        refill_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._capacity = float(capacity)
        self._refill = float(refill_per_second)
        self._clock = clock
        self._tokens = float(capacity)
        self._last = clock()

    def allow(self, *, now: float | None = None) -> bool:
        """按经过时间补充令牌，有余额则消耗 1 个并放行。"""
        current = self._clock() if now is None else now
        elapsed = max(0.0, current - self._last)
        self._tokens = min(self._capacity, self._tokens + elapsed * self._refill)
        self._last = current
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


class TenantRateLimiter:
    """按租户懒加载令牌桶；当前为单进程内存实现，多实例间不共享配额。"""

    def __init__(
        self,
        capacity: int,
        refill_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._capacity = capacity
        self._refill = refill_per_second
        self._clock = clock
        self._buckets: dict[str, TokenBucket] = {}

    def allow(self, tenant_id: str) -> bool:
        """取（或创建）租户令牌桶并尝试放行一次请求。"""
        bucket = self._buckets.get(tenant_id)
        if bucket is None:
            bucket = TokenBucket(self._capacity, self._refill, self._clock)
            self._buckets[tenant_id] = bucket
        return bucket.allow()


__all__ = ["TenantRateLimiter", "TokenBucket"]