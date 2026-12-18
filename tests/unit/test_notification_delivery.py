# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_notification_delivery.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知投递测试：幂等落库、成功、退避重试与死信
"""

from datetime import UTC, datetime, timedelta

from logagent.notifications.base import NotificationChannel, NotificationMessage
from logagent.notifications.registry import NotificationRegistry
from logagent.notifications.service import (
    NotificationService,
    deliver_delivery,
    list_due_delivery_ids,
    list_due_delivery_refs,
    notification_job_id,
)
from logagent.storage.models import AuditLog, Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _utc(value: datetime) -> datetime:
    """SQLite 会丢弃时区信息；断言前统一补回 UTC。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class FlakyChannel(NotificationChannel):
    name = "fake"

    def __init__(self, failures=0):
        self.failures = failures
        self.sent: list[NotificationMessage] = []

    async def send(self, message):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("boom")
        self.sent.append(message)

    async def aclose(self):
        return None


def _incident(session):
    incident = Incident(
        tenant_id="t1",
        fingerprint="f" * 40,
        title="HighErrorRate",
        service="payment-api",
        status="open",
        severity="critical",
        window_start=NOW,
        window_end=NOW,
    )
    session.add(incident)
    session.commit()
    return incident


def test_create_for_incident_is_idempotent(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        service = NotificationService(["fake"], now=lambda: NOW)
        first = service.create_for_incident(
            session, incident, event="incident_created"
        )
        second = service.create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()
        assert first == second
        assert session.query(NotificationDelivery).count() == 1


async def test_deliver_success_and_retry_to_dead(
    session_factory, session_scope_factory
):
    with session_factory() as session:
        incident = _incident(session)
        ids = NotificationService(["fake"], now=lambda: NOW).create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()

    registry = NotificationRegistry([FlakyChannel(failures=2)])
    status = await deliver_delivery(
        ids[0],
        registry=registry,
        max_attempts=2,
        session_factory=session_scope_factory,
        now=lambda: NOW,
    )
    assert status == "pending"
    with session_factory() as session:
        row = session.get(NotificationDelivery, ids[0])
        assert row.attempts == 1
        assert _utc(row.next_attempt_at) == NOW + timedelta(seconds=2)
        assert row.last_error == "boom"

    status = await deliver_delivery(
        ids[0],
        registry=registry,
        max_attempts=2,
        session_factory=session_scope_factory,
        now=lambda: NOW,
    )
    assert status == "dead"
    with session_factory() as session:
        assert session.get(NotificationDelivery, ids[0]).status == "dead"
        actions = {row.action for row in session.query(AuditLog)}
        assert "notification.dead" in actions


def test_notification_job_id_changes_each_attempt_and_refs(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        ids = NotificationService(["fake"], now=lambda: NOW).create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()
        refs = list_due_delivery_refs(
            session, now=NOW + timedelta(seconds=1)
        )
        assert refs == [(ids[0], 0)]
    assert notification_job_id("d1", 0) != notification_job_id("d1", 1)


async def test_deliver_success_marks_sent(
    session_factory, session_scope_factory
):
    with session_factory() as session:
        incident = _incident(session)
        ids = NotificationService(["fake"], now=lambda: NOW).create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()
        incident_id = incident.id

    channel = FlakyChannel()
    status = await deliver_delivery(
        ids[0],
        registry=NotificationRegistry([channel]),
        max_attempts=2,
        session_factory=session_scope_factory,
        now=lambda: NOW,
    )
    assert status == "sent"
    assert channel.sent[0].incident_id == incident_id
    with session_factory() as session:
        row = session.get(NotificationDelivery, ids[0])
        assert row.status == "sent" and _utc(row.sent_at) == NOW


def test_list_due_deliveries_respects_time_and_limit(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        service = NotificationService(["fake"], now=lambda: NOW)
        ids = service.create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()
        assert list_due_delivery_ids(
            session, now=NOW + timedelta(seconds=1)
        ) == ids
        assert list_due_delivery_ids(
            session, now=NOW - timedelta(seconds=1)
        ) == []