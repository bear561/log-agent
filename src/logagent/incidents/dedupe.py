# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/dedupe.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 去重与风暴抑制决策：窗口合并、滚动计数与严重度升级
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from logagent.models.incident import AlertPayload

SEVERITY_RANK: dict[str, int] = {
    "critical": 4,
    "high": 3,
    "warning": 2,
    "info": 1,
}


@dataclass(frozen=True)
class IncidentSnapshot:
    """当前事故的只读快照，供纯决策函数使用。"""

    id: str
    status: str
    severity: str
    occurrence_count: int
    storm_count: int
    storm_window_start: datetime
    last_seen_at: datetime
    window_start: datetime
    window_end: datetime


@dataclass(frozen=True)
class DedupeDecision:
    action: Literal["create", "dedupe", "suppress"]
    occurrence_count: int
    storm_count: int
    storm_window_start: datetime
    window_start: datetime
    window_end: datetime
    severity: str
    storm_started: bool = False


def higher_severity(a: str, b: str) -> str:
    """返回两者中更严重的级别；未知级别按最低处理。"""
    return b if SEVERITY_RANK.get(b, 0) > SEVERITY_RANK.get(a, 0) else a


def decide(
    existing: IncidentSnapshot | None,
    alert: AlertPayload,
    *,
    now: datetime,
    dedupe_window: timedelta,
    storm_threshold: int,
) -> DedupeDecision:
    """决定新建事故、合并到既有事故，还是作为风暴抑制。"""
    if (
        existing is None
        or existing.status == "closed"
        or now - existing.last_seen_at > dedupe_window
    ):
        return DedupeDecision(
            action="create",
            occurrence_count=1,
            storm_count=1,
            storm_window_start=now,
            window_start=alert.starts_at,
            window_end=now,
            severity=alert.severity,
        )

    occurrence_count = existing.occurrence_count + 1
    if now - existing.storm_window_start > dedupe_window:
        storm_count = 1
        storm_window_start = now
    else:
        storm_count = existing.storm_count + 1
        storm_window_start = existing.storm_window_start

    action: Literal["dedupe", "suppress"] = (
        "suppress" if storm_count > storm_threshold else "dedupe"
    )
    return DedupeDecision(
        action=action,
        occurrence_count=occurrence_count,
        storm_count=storm_count,
        storm_window_start=storm_window_start,
        window_start=min(existing.window_start, alert.starts_at),
        window_end=max(existing.window_end, now),
        severity=higher_severity(existing.severity, alert.severity),
        storm_started=(
            action == "suppress" and storm_count == storm_threshold + 1
        ),
    )


__all__ = [
    "SEVERITY_RANK",
    "DedupeDecision",
    "IncidentSnapshot",
    "decide",
    "higher_severity",
]