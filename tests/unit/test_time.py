# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_time.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 时间解析与查询窗口解析测试
"""

from datetime import UTC, datetime

import pytest

from logagent.utils.time import parse_time, resolve_window

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def test_relative_minutes() -> None:
    assert parse_time("30m", now=NOW) == datetime(2026, 12, 2, 11, 30, tzinfo=UTC)


def test_relative_hours() -> None:
    assert parse_time("2h", now=NOW) == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def test_iso8601_z() -> None:
    assert parse_time("2026-12-02T10:00:00Z") == datetime(
        2026, 12, 2, 10, 0, tzinfo=UTC
    )


def test_now() -> None:
    assert parse_time("now", now=NOW) == NOW


def test_naive_iso_is_treated_as_utc() -> None:
    parsed = parse_time("2026-12-02T10:00:00")
    assert parsed.tzinfo == UTC


def test_resolve_window_defaults() -> None:
    start, end = resolve_window("2h", None, now=NOW)
    assert end == NOW
    assert start == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def test_resolve_window_with_until() -> None:
    start, end = resolve_window("2026-12-02T09:00:00Z", "2026-12-02T10:00:00Z")
    assert start == datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def test_invalid_relative_value() -> None:
    with pytest.raises(ValueError):
        parse_time("yesterday")


def test_since_must_be_before_until() -> None:
    with pytest.raises(ValueError):
        resolve_window("1h", "2h", now=NOW)
