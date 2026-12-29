# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_file_source_text.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 文件日志源纯文本行回退与健康状态测试
"""

from datetime import UTC, datetime, timedelta

import pytest

from logagent.models.log import LogQuery
from logagent.sources import FileSource


@pytest.mark.asyncio
async def test_plain_text_line_fallback(tmp_path) -> None:
    path = tmp_path / "app.log"
    path.write_text(
        "2026-12-02 10:00:00 ERROR database connection pool exhausted\n",
        encoding="utf-8",
    )

    source = FileSource(path)
    query = LogQuery(
        start=datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
        end=datetime(2026, 12, 2, 11, 0, tzinfo=UTC),
        keywords=["pool"],
    )

    events = await source.search(query)

    assert len(events) == 1
    assert events[0].level == "error"
    assert events[0].message.startswith("2026-12-02")


@pytest.mark.asyncio
async def test_nginx_access_and_error_logs_are_parsed(tmp_path) -> None:
    access = tmp_path / "access.log"
    access.write_text(
        '172.19.0.1 - - [24/Dec/2026:07:33:46 +0000] '
        '"GET / HTTP/1.1" 200 453 "-" "curl"\n'
        '172.19.0.1 - - [24/Dec/2026:07:34:02 +0000] '
        '"POST /api/order HTTP/1.1" 502 37 "-" "curl"\n',
        encoding="utf-8",
    )
    error = tmp_path / "error.log"
    error.write_text(
        "2026/12/24 07:33:30 [error] 1#1: upstream timed out\n",
        encoding="utf-8",
    )
    query = LogQuery(
        start=datetime(2026, 12, 24, 7, 0, tzinfo=UTC),
        end=datetime(2026, 12, 24, 8, 0, tzinfo=UTC),
        order="asc",
    )

    access_source = FileSource(access, default_service="frontend")
    access_events = await access_source.search(query)
    assert [event.service for event in access_events] == ["frontend", "frontend"]
    assert access_events[0].ts == datetime(
        2026, 12, 24, 7, 33, 46, tzinfo=UTC
    )
    assert access_events[0].level is None
    assert access_events[1].level == "error"

    error_source = FileSource(error, default_service="frontend")
    error_events = await error_source.search(query)
    assert len(error_events) == 1
    assert error_events[0].ts == datetime(
        2026, 12, 24, 7, 33, 30, tzinfo=UTC
    )
    assert error_events[0].level == "error"


@pytest.mark.asyncio
async def test_multiline_stack_trace_inherits_head_timestamp(tmp_path) -> None:
    path = tmp_path / "app.log"
    path.write_text(
        "2026-12-02 10:00:00 ERROR request failed\n"
        "\tat com.example.Foo.bar(Foo.java:10)\n"
        "Caused by: java.lang.IllegalStateException: boom\n"
        "\tat com.example.Baz.qux(Baz.java:20)\n"
        "2026-12-02 10:00:01 INFO recovered\n",
        encoding="utf-8",
    )
    source = FileSource(path, default_service="payment-api")

    events = await source.search(
        LogQuery(
            start=datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
            end=datetime(2026, 12, 2, 11, 0, tzinfo=UTC),
            order="asc",
        )
    )

    assert len(events) == 2
    error, info = events
    assert error.id == "file:1"
    assert error.ts == datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    assert error.level == "error"
    assert error.service == "payment-api"
    assert "Foo.java:10" in error.message
    assert "Caused by" in error.message
    assert error.message.count("\n") == 3
    assert info.ts == datetime(2026, 12, 2, 10, 0, 1, tzinfo=UTC)
    assert info.level == "info"


@pytest.mark.asyncio
async def test_plain_text_without_timestamp_uses_file_mtime(tmp_path) -> None:
    path = tmp_path / "app.log"
    path.write_text("line without any timestamp\n", encoding="utf-8")
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    source = FileSource(path, default_service="frontend")

    events = await source.search(
        LogQuery(
            start=mtime - timedelta(minutes=1),
            end=mtime + timedelta(minutes=1),
            services=["frontend"],
        )
    )

    assert len(events) == 1
    assert events[0].ts == mtime
    assert events[0].service == "frontend"


@pytest.mark.asyncio
async def test_health_is_false_for_missing_file(tmp_path) -> None:
    source = FileSource(tmp_path / "missing.log")
    assert await source.health() is False
