# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/events.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Redis 事件发布/订阅：事件键、事件接收器与 TTL 管理
"""

from __future__ import annotations

import json
from typing import Any, Protocol

import redis.asyncio as aioredis

EVENT_KEY_PREFIX = "logagent:events:"
EVENT_MAXLEN = 2000


def event_key(run_id: str) -> str:
    """生成某次运行的事件 Stream 键。"""
    return f"{EVENT_KEY_PREFIX}{run_id}"


class EventSink(Protocol):
    async def publish(self, event: dict[str, Any]) -> None: ...

    async def aclose(self) -> None: ...


class RedisEventSink:
    """把运行事件追加到有长度上限的 Redis Stream。

    Stream 用同一套机制同时支持迟到订阅者从 0 重放和实时追尾，
    避免 pub/sub 在订阅与发布之间的竞态。
    """

    def __init__(self, redis: aioredis.Redis, run_id: str, ttl_seconds: int) -> None:
        self._redis = redis
        self._key = event_key(run_id)
        self._ttl = ttl_seconds

    async def publish(self, event: dict[str, Any]) -> None:
        """序列化事件写入有长度上限的 Stream；done 事件到达后设置 TTL。"""
        payload = json.dumps(event, ensure_ascii=False, default=str)
        await self._redis.xadd(self._key, {"data": payload}, maxlen=EVENT_MAXLEN)
        if event.get("type") == "done":
            await self._redis.expire(self._key, self._ttl)

    async def aclose(self) -> None:
        await self._redis.aclose()


__all__ = ["EVENT_KEY_PREFIX", "EVENT_MAXLEN", "EventSink", "RedisEventSink", "event_key"]
