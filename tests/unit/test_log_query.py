# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_log_query.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 日志查询模型测试：时间窗口、级别归一化与限制边界
"""

from datetime import datetime

import pytest
from pydantic import ValidationError

from logagent.models.log import LogQuery, normalize_level


def _query(**overrides: object) -> LogQuery:
    payload: dict[str, object] = {
        "start": datetime(2026, 12, 2, 10, 0),
        "end": datetime(2026, 12, 2, 11, 0),
    }
    payload.update(overrides)
    return LogQuery(**payload)


def test_naive_window_is_utc() -> None:
    query = _query()
    assert query.start.tzinfo is not None
    assert query.end.tzinfo is not None


def test_inverted_window_rejected() -> None:
    with pytest.raises(ValidationError):
        _query(start=datetime(2026, 12, 2, 12, 0), end=datetime(2026, 12, 2, 11, 0))


def test_level_aliases_normalized() -> None:
    query = _query(levels=["WARNING", "ERR", "FATAL"])
    assert query.levels == ["warn", "error", "error"]


def test_level_normalization() -> None:
    assert normalize_level("WARNING") == "warn"
    assert normalize_level("Critical") == "error"
    assert normalize_level(None) is None


def test_limit_bounds() -> None:
    with pytest.raises(ValidationError):
        _query(limit=0)
    with pytest.raises(ValidationError):
        _query(limit=501)
