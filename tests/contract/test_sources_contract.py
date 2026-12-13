# -*- coding: utf-8 -*-
"""
@File    : tests/contract/test_sources_contract.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 日志源适配器契约测试：能力、时间窗口、过滤、限制与聚合
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from logagent.models.log import (
    FieldFilter,
    FieldOp,
    LogEvent,
    LogQuery,
)
from logagent.sources import FakeSource, FileSource
from logagent.sources.base import LogSource

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _events() -> list[LogEvent]:
    return [
        LogEvent(
            id="1",
            ts=NOW - timedelta(minutes=10),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
            trace_id="trace-1",
            host="node-1",
            attrs={"region": "cn"},
        ),
        LogEvent(
            id="2",
            ts=NOW - timedelta(minutes=5),
            service="order-api",
            level="warn",
            message="slow query took 1200ms",
            trace_id="trace-2",
            host="node-2",
            attrs={"region": "cn"},
        ),
        LogEvent(
            id="3",
            ts=NOW - timedelta(minutes=3),
            service="payment-api",
            level="error",
            message="database connection pool exhausted",
            trace_id="trace-3",
            host="node-3",
            attrs={"region": "cn"},
        ),
        LogEvent(
            id="4",
            ts=NOW - timedelta(minutes=1),
            service="user-api",
            level="info",
            message="user login succeeded",
            trace_id="trace-4",
            host="node-4",
            attrs={"region": "us"},
        ),
        LogEvent(
            id="5",
            ts=NOW - timedelta(days=2),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
            trace_id="trace-5",
            host="node-5",
            attrs={"region": "cn"},
        ),
    ]


def _write_jsonl(path: Path, events: list[LogEvent]) -> Path:
    lines = []
    for event in events:
        lines.append(
            json.dumps(
                {
                    "id": event.id,
                    "ts": event.ts.isoformat(),
                    "service": event.service,
                    "level": event.level,
                    "message": event.message,
                    "trace_id": event.trace_id,
                    "host": event.host,
                    "attrs": event.attrs,
                },
                ensure_ascii=False,
            )
        )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@pytest.fixture(params=["fake", "file"])
def log_source(request: pytest.FixtureRequest, tmp_path: Path) -> LogSource:
    events = _events()
    if request.param == "fake":
        return FakeSource(events=events)
    return FileSource(_write_jsonl(tmp_path / "app.jsonl", events))


def _query(**overrides: object) -> LogQuery:
    payload: dict[str, object] = {
        "start": NOW - timedelta(hours=1),
        "end": NOW + timedelta(minutes=1),
        "limit": 100,
    }
    payload.update(overrides)
    return LogQuery(**payload)


def test_capabilities(log_source: LogSource) -> None:
    capabilities = log_source.capabilities()
    assert capabilities.search is True
    assert capabilities.aggregate is True


@pytest.mark.asyncio
async def test_search_respects_time_window(log_source: LogSource) -> None:
    events = await log_source.search(_query())
    assert {event.id for event in events} == {"1", "2", "3", "4"}
    assert [event.id for event in events] == ["4", "3", "2", "1"]


@pytest.mark.asyncio
async def test_level_filter(log_source: LogSource) -> None:
    events = await log_source.search(_query(levels=["ERROR"]))
    assert {event.id for event in events} == {"1", "3"}


@pytest.mark.asyncio
async def test_service_filter(log_source: LogSource) -> None:
    events = await log_source.search(_query(services=["payment-api"]))
    assert {event.id for event in events} == {"1", "3"}


@pytest.mark.asyncio
async def test_keyword_filter(log_source: LogSource) -> None:
    events = await log_source.search(_query(keywords=["timeout"]))
    assert {event.id for event in events} == {"1"}


@pytest.mark.asyncio
async def test_field_filter(log_source: LogSource) -> None:
    events = await log_source.search(
        _query(filters=[FieldFilter(field="attrs.region", op=FieldOp.EQ, value="cn")])
    )
    assert {event.id for event in events} == {"1", "2", "3"}


@pytest.mark.asyncio
async def test_limit_and_order(log_source: LogSource) -> None:
    events = await log_source.search(_query(limit=2))
    assert [event.id for event in events] == ["4", "3"]


@pytest.mark.asyncio
async def test_aggregate_by_service(log_source: LogSource) -> None:
    buckets = await log_source.aggregate(_query(), ["service"])
    counts = {bucket.key["service"]: bucket.count for bucket in buckets}
    assert counts == {"payment-api": 2, "order-api": 1, "user-api": 1}
