# -*- coding: utf-8 -*-
"""
@File    : src/logagent/utils/time.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 时间解析工具：UTC 归一化、相对时间与查询窗口解析
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_RELATIVE = re.compile(r"^(\d+)\s*([smhdw])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def utcnow() -> datetime:
    """返回当前 UTC 时间。"""
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """将无时区时间视为 UTC；带时区时间统一转换为 UTC。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_time(
    value: str | None,
    *,
    now: datetime | None = None,
    default: datetime | None = None,
) -> datetime:
    """解析 'now'、相对时间窗（30m/2h/1d/1w）或 ISO8601。"""
    now = ensure_utc(now) if now else utcnow()
    if value is None or not value.strip():
        if default is not None:
            return ensure_utc(default)
        raise ValueError("时间参数不能为空")

    raw = value.strip()
    lowered = raw.lower()
    if lowered == "now":
        return now

    match = _RELATIVE.match(lowered)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        return now - timedelta(seconds=amount * _UNIT_SECONDS[unit])

    normalized = raw
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"

    try:
        return ensure_utc(datetime.fromisoformat(normalized))
    except ValueError as exc:
        raise ValueError(
            f"无法解析时间 '{value}'，支持 now、30m、2h、1d 或 ISO8601"
        ) from exc


def resolve_window(
    since: str | None,
    until: str | None,
    *,
    default_hours: int = 1,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """解析 since/until 为 (start, end) UTC 时间窗；缺省 end=now、start=end-default_hours。"""
    current = ensure_utc(now) if now else utcnow()
    end = parse_time(until, now=current, default=current)
    start = parse_time(since, now=current, default=end - timedelta(hours=default_hours))
    if start >= end:
        raise ValueError("since 必须早于 until")
    return start, end
