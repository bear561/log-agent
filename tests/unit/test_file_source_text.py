# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_file_source_text.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 文件日志源纯文本行回退与健康状态测试
"""

from datetime import UTC, datetime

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
async def test_health_is_false_for_missing_file(tmp_path) -> None:
    source = FileSource(tmp_path / "missing.log")
    assert await source.health() is False
