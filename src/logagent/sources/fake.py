# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/fake.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 内存假日志源：用于开发、演示与测试
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta

from logagent.models.log import (
    Bucket,
    FieldInfo,
    LogEvent,
    LogQuery,
    SourceCapabilities,
)
from logagent.sources.base import LogSource
from logagent.sources.querying import aggregate_events, apply_query
from logagent.utils.time import utcnow

_DEMO_MESSAGES: list[tuple[str, str]] = [
    ("info", "order created successfully"),
    ("info", "payment succeeded in 132ms"),
    ("warn", "slow query took 1200ms on orders table"),
    ("error", "payment failed: timeout calling bank-gateway"),
    ("error", "database connection pool exhausted"),
    (
        "error",
        "NullPointerException at com.example.PaymentService.applyCoupon(PaymentService.java:142)",
    ),
    ("info", "user login succeeded"),
    ("debug", "cache hit ratio 0.92"),
    ("info", "inventory reserved for order"),
    ("warn", "retrying downstream request attempt=2"),
]

_SERVICES = ["payment-api", "order-api", "user-api"]


class FakeSource(LogSource):
    """确定性的内存日志源，用于测试和演示。"""

    def __init__(
        self,
        events: list[LogEvent] | None = None,
        *,
        now: datetime | None = None,
        seed: int = 42,
        count: int = 240,
        name: str = "fake",
    ) -> None:
        self.name = name
        self._events = list(events) if events is not None else self._generate(
            now=now or utcnow(), seed=seed, count=count
        )

    def capabilities(self) -> SourceCapabilities:
        """声明假日志源支持检索、聚合与字段 schema，时间窗上限 168 小时。"""
        return SourceCapabilities(
            search=True,
            aggregate=True,
            tail=False,
            field_schema=True,
            max_range_hours=168,
        )

    async def search(self, query: LogQuery) -> list[LogEvent]:
        await asyncio.sleep(0)
        return apply_query(self._events, query)

    async def aggregate(self, query: LogQuery, group_by: list[str]) -> list[Bucket]:
        await asyncio.sleep(0)
        return aggregate_events(self._events, query, group_by)

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        names = {"ts", "service", "level", "message", "trace_id", "host", "region"}
        return [FieldInfo(name=name) for name in sorted(names)]

    def all_events(self) -> list[LogEvent]:
        """返回内部事件列表的浅拷贝。"""
        return list(self._events)

    @staticmethod
    def _generate(*, now: datetime, seed: int, count: int) -> list[LogEvent]:
        """按固定种子生成倒序排列的演示日志事件。"""
        rng = random.Random(seed)
        events: list[LogEvent] = []
        for index in range(count):
            level, message = rng.choice(_DEMO_MESSAGES)
            service = _SERVICES[index % len(_SERVICES)]
            timestamp = now - timedelta(minutes=5 * index)
            events.append(
                LogEvent(
                    id=f"fake:{index}",
                    ts=timestamp,
                    service=service,
                    level=level,
                    message=message,
                    trace_id=f"trace-{index:05d}",
                    host=f"node-{index % 4}",
                    attrs={
                        "region": "cn-shanghai",
                        "env": "prod",
                        "latency_ms": rng.randint(5, 2500),
                    },
                    raw=message,
                )
            )
        return events


__all__ = ["FakeSource"]
