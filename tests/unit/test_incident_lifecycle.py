# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_incident_lifecycle.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 事故生命周期状态机测试：合法转换、非法转换与时间戳
"""

from datetime import UTC, datetime

import pytest

from logagent.incidents.lifecycle import (
    InvalidTransition,
    can_transition,
    ensure_transition,
    transition_incident,
)
from logagent.models.alert import IncidentStatus
from logagent.storage.models import Incident

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _incident(status="open"):
    return Incident(
        tenant_id="t1",
        fingerprint="f" * 40,
        title="x",
        status=status,
        severity="warning",
        window_start=NOW,
        window_end=NOW,
    )


def test_allowed_and_forbidden_transitions():
    assert can_transition(IncidentStatus.OPEN, IncidentStatus.ACKNOWLEDGED)
    assert can_transition(IncidentStatus.CLOSED, IncidentStatus.OPEN)
    assert not can_transition(IncidentStatus.OPEN, IncidentStatus.ANALYZED)
    with pytest.raises(InvalidTransition, match="open -> analyzed"):
        ensure_transition(IncidentStatus.OPEN, IncidentStatus.ANALYZED)


def test_transition_sets_and_clears_timestamps():
    incident = _incident()
    assert transition_incident(incident, IncidentStatus.ACKNOWLEDGED, now=NOW) == "open"
    assert incident.status == "acknowledged"
    assert incident.acknowledged_at == NOW
    transition_incident(incident, IncidentStatus.CLOSED, now=NOW)
    assert incident.closed_at == NOW
    transition_incident(incident, IncidentStatus.OPEN, now=NOW)
    assert incident.status == "open"
    assert incident.acknowledged_at is None and incident.closed_at is None