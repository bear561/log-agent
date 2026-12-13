# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_alert_ingest.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警入库测试：幂等、去重、风暴、租户隔离与审计/通知
"""

from datetime import UTC, datetime, timedelta

from logagent.config import Settings
from logagent.incidents.ingest import AlertIngestService
from logagent.models.alert import AlertDecision
from logagent.notifications.service import NotificationService
from logagent.storage.models import (
    AlertEvent,
    AuditLog,
    Incident,
    NotificationDelivery,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _settings(**kw):
    base = dict(
        environment="test",
        notification_channels=["fake"],
        alert_storm_threshold=20,
        alert_dedupe_window_minutes=30,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def _payload(
    name="HighErrorRate",
    service="payment-api",
    severity="critical",
    starts="2026-12-13T11:50:00Z",
):
    return {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": name,
                    "service": service,
                    "severity": severity,
                },
                "annotations": {"summary": "x"},
                "startsAt": starts,
            }
        ]
    }


def _service(settings=None, now=NOW):
    settings = settings or _settings()
    return AlertIngestService(
        settings,
        NotificationService(settings.notification_channels, now=lambda: now),
        clock=lambda: now,
    )


def test_first_alert_creates_incident_event_audit_and_delivery(session_factory):
    with session_factory() as session:
        result = _service().ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="req-1",
        )
        session.commit()
        assert result.received == 1
        assert result.results[0].decision is AlertDecision.CREATED
        incident = session.query(Incident).one()
        assert incident.occurrence_count == 1
        assert incident.fingerprint == result.results[0].fingerprint
        assert session.query(AlertEvent).count() == 1
        assert session.query(NotificationDelivery).count() == 1
        actions = {row.action for row in session.query(AuditLog)}
        assert {"alert.received", "incident.created"} <= actions


def test_duplicate_alert_dedupes_without_new_notification(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="req-1",
        )
        result = service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="req-2",
        )
        session.commit()
        assert result.results[0].decision is AlertDecision.DEDUPED
        incident = session.query(Incident).one()
        assert incident.occurrence_count == 2
        assert session.query(NotificationDelivery).count() == 1


def test_same_idempotency_key_is_replay(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="req-1",
        )
        result = service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="req-1",
        )
        session.commit()
        assert result.results[0].decision is AlertDecision.REPLAY
        assert session.query(Incident).one().occurrence_count == 1
        actions = [row.action for row in session.query(AuditLog)]
        assert actions.count("alert.received") == 2


def test_stale_alert_creates_new_incident(session_factory):
    with session_factory() as session:
        later = NOW + timedelta(minutes=31)
        _service(now=NOW).ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="a",
        )
        result = _service(now=later).ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="b",
        )
        session.commit()
        assert result.results[0].decision is AlertDecision.CREATED
        assert session.query(Incident).count() == 2


def test_storm_suppresses_and_sends_one_summary(session_factory):
    settings = _settings(alert_storm_threshold=3)
    with session_factory() as session:
        service = _service(settings)
        decisions = []
        for i in range(5):
            result = service.ingest(
                session,
                tenant_id="t1",
                provider="alertmanager",
                payload=_payload(),
                idempotency_key=f"r{i}",
            )
            decisions.append(result.results[0].decision)
        session.commit()
        assert decisions == [
            AlertDecision.CREATED,
            AlertDecision.DEDUPED,
            AlertDecision.DEDUPED,
            AlertDecision.SUPPRESSED,
            AlertDecision.SUPPRESSED,
        ]
        assert session.query(Incident).one().occurrence_count == 5
        events = {row.event for row in session.query(NotificationDelivery)}
        assert events == {"incident_created", "storm_detected"}


def test_tenant_isolation(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="a",
        )
        service.ingest(
            session,
            tenant_id="t2",
            provider="alertmanager",
            payload=_payload(),
            idempotency_key="a",
        )
        session.commit()
        assert session.query(Incident).count() == 2


def test_no_header_duplicates_dedupe_and_storm(session_factory):
    settings = _settings(alert_storm_threshold=2)
    with session_factory() as session:
        service = _service(settings)
        decisions = []
        for _ in range(3):
            result = service.ingest(
                session,
                tenant_id="t1",
                provider="alertmanager",
                payload=_payload(),
                idempotency_key=None,
            )
            decisions.append(result.results[0].decision)
        session.commit()
        assert decisions == [
            AlertDecision.CREATED,
            AlertDecision.DEDUPED,
            AlertDecision.SUPPRESSED,
        ]
        assert session.query(Incident).one().occurrence_count == 3
        events = {row.event for row in session.query(NotificationDelivery)}
        assert events == {"incident_created", "storm_detected"}


def test_no_header_stale_alert_creates_new_incident(session_factory):
    with session_factory() as session:
        later = NOW + timedelta(minutes=31)
        _service(now=NOW).ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key=None,
        )
        result = _service(now=later).ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key=None,
        )
        session.commit()
        assert result.results[0].decision is AlertDecision.CREATED
        assert session.query(Incident).count() == 2


def test_no_header_closed_incident_creates_new_incident(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key=None,
        )
        incident = session.query(Incident).one()
        incident.status = "closed"
        session.commit()
        result = service.ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key=None,
        )
        session.commit()
        assert result.results[0].decision is AlertDecision.CREATED
        assert session.query(Incident).count() == 2


def test_forced_idempotency_conflict_replays(session_factory, monkeypatch):
    service = _service()
    original = service._find_event
    calls = {"n": 0}

    def flaky_find(db, tenant_id, key):
        calls["n"] += 1
        if calls["n"] <= 2:
            return None
        return original(db, tenant_id, key)

    monkeypatch.setattr(service, "_find_event", flaky_find)
    with session_factory() as session:
        first = service.ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key="req-1",
        )
        second = service.ingest(
            session, tenant_id="t1", provider="alertmanager",
            payload=_payload(), idempotency_key="req-1",
        )
        session.commit()
        assert first.results[0].decision is AlertDecision.CREATED
        assert second.results[0].decision is AlertDecision.REPLAY
        assert session.query(Incident).count() == 1
        assert session.query(AlertEvent).count() == 1


def test_postgres_fingerprint_lock_is_acquired(session_factory, monkeypatch):
    with session_factory() as session:
        executed: list[dict] = []

        class FakeDialect:
            name = "postgresql"

        class FakeBind:
            dialect = FakeDialect()

        monkeypatch.setattr(session, "get_bind", lambda: FakeBind())
        monkeypatch.setattr(
            session,
            "execute",
            lambda statement, params=None: executed.append(params),
        )
        AlertIngestService._lock_fingerprint_row(session, "t1", "fp")
        assert executed and executed[0]["key"] == "t1:fp"


def test_multi_alert_payload_can_include_resolved_without_closing(session_factory):
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "A", "service": "s"},
                "annotations": {},
                "startsAt": "2026-12-13T11:50:00Z",
            },
            {
                "status": "resolved",
                "labels": {"alertname": "A", "service": "s"},
                "annotations": {},
                "startsAt": "2026-12-13T11:50:00Z",
            },
        ]
    }
    with session_factory() as session:
        service = _service()
        first = service.ingest(
            session,
            tenant_id="t1",
            provider="alertmanager",
            payload=payload,
            idempotency_key="r",
        )
        session.commit()
        assert first.received == 2
        assert session.query(Incident).one().status == "open"