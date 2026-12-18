# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_dedupe.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 去重与风暴抑制决策测试：窗口、严重度与计数复位
"""

from datetime import UTC, datetime, timedelta

from logagent.incidents.dedupe import IncidentSnapshot, decide
from logagent.models.incident import AlertPayload

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=30)


def _alert(starts_at=NOW, severity="warning"):
    return AlertPayload(
        source="generic",
        name="X",
        service="svc",
        severity=severity,
        starts_at=starts_at,
    )


def _snapshot(**kw):
    base = dict(
        id="i1",
        status="open",
        severity="warning",
        occurrence_count=1,
        storm_count=1,
        storm_window_start=NOW - timedelta(minutes=5),
        last_seen_at=NOW - timedelta(minutes=5),
        window_start=NOW - timedelta(minutes=5),
        window_end=NOW,
    )
    base.update(kw)
    return IncidentSnapshot(**base)


def test_create_when_missing_closed_or_stale():
    for existing in (
        None,
        _snapshot(status="closed"),
        _snapshot(last_seen_at=NOW - WINDOW - timedelta(seconds=1)),
    ):
        decision = decide(
            existing, _alert(), now=NOW, dedupe_window=WINDOW, storm_threshold=20
        )
        assert decision.action == "create"
        assert decision.occurrence_count == 1


def test_dedupe_increments_and_escalates_severity():
    decision = decide(
        _snapshot(), _alert(severity="critical"), now=NOW,
        dedupe_window=WINDOW, storm_threshold=20,
    )
    assert decision.action == "dedupe"
    assert decision.occurrence_count == 2
    assert decision.severity == "critical"


def test_storm_threshold_suppresses_after_limit_and_starts_once():
    existing = _snapshot(
        storm_count=20, storm_window_start=NOW - timedelta(minutes=5)
    )
    decision = decide(
        existing, _alert(), now=NOW, dedupe_window=WINDOW, storm_threshold=20
    )
    assert decision.action == "suppress"
    assert decision.storm_count == 21
    assert decision.storm_started is True

    existing = _snapshot(
        storm_count=21, storm_window_start=NOW - timedelta(minutes=5)
    )
    again = decide(
        existing, _alert(), now=NOW, dedupe_window=WINDOW, storm_threshold=20
    )
    assert again.action == "suppress"
    assert again.storm_started is False


def test_storm_counter_resets_after_its_window():
    existing = _snapshot(
        storm_count=99, storm_window_start=NOW - WINDOW - timedelta(seconds=1)
    )
    decision = decide(
        existing, _alert(), now=NOW, dedupe_window=WINDOW, storm_threshold=20
    )
    assert decision.action == "dedupe"
    assert decision.storm_count == 1
    assert decision.storm_window_start == NOW