# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_alert_storage.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警持久化模型测试：默认值与幂等唯一约束
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from logagent.storage.models import AlertEvent, Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _incident(session, tenant="t1", fingerprint="f" * 40):
    incident = Incident(
        tenant_id=tenant,
        fingerprint=fingerprint,
        title="x",
        status="open",
        severity="warning",
        window_start=NOW,
        window_end=NOW,
    )
    session.add(incident)
    session.flush()
    return incident


def test_incident_alert_defaults(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        assert incident.occurrence_count == 1
        assert incident.storm_count == 1
        assert incident.last_seen_at is not None
        assert incident.storm_window_start is not None


def test_alert_event_idempotency_is_unique(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        common = dict(
            tenant_id="t1",
            provider="generic",
            idempotency_key="k1",
            fingerprint="f" * 40,
            incident_id=incident.id,
            decision="created",
            payload={},
        )
        session.add(AlertEvent(**common))
        session.commit()
        session.add(AlertEvent(**common))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_notification_delivery_idempotency_is_unique(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        common = dict(
            tenant_id="t1",
            incident_id=incident.id,
            channel="log",
            event="incident_created",
            idempotency_key="d1",
            payload={"title": "x"},
        )
        session.add(NotificationDelivery(**common))
        session.commit()
        session.add(NotificationDelivery(**common))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()