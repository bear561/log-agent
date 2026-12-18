# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_incidents.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 事故 API 测试：租户隔离、生命周期动作与审计
"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import incidents as incidents_module
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


@pytest.fixture
def incident_client(session_factory, monkeypatch):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    async def fake_enqueue(*args, **kwargs):
        return None

    monkeypatch.setattr(incidents_module, "enqueue_job", fake_enqueue)
    with TestClient(app) as client:
        client.session_factory = session_factory
        yield client


def _incident(session, tenant="t1", status="open", title="HighErrorRate"):
    incident = Incident(
        tenant_id=tenant,
        fingerprint="f" * 40,
        title=title,
        service="payment-api",
        status=status,
        severity="critical",
        window_start=NOW,
        window_end=NOW,
        last_seen_at=NOW,
    )
    session.add(incident)
    session.commit()
    return incident


def test_list_and_get_are_tenant_scoped(incident_client):
    with incident_client.session_factory() as session:
        incident = _incident(session, tenant="t1")
        _incident(session, tenant="t2")
        incident_id = incident.id
    ok = incident_client.get("/v1/incidents", headers={"X-Tenant-Id": "t1"})
    assert ok.status_code == 200
    assert [row["id"] for row in ok.json()["incidents"]] == [incident_id]
    detail = incident_client.get(
        f"/v1/incidents/{incident_id}", headers={"X-Tenant-Id": "t1"}
    )
    assert detail.status_code == 200
    assert detail.json()["service"] == "payment-api"
    other = incident_client.get(
        f"/v1/incidents/{incident_id}", headers={"X-Tenant-Id": "t2"}
    )
    assert other.status_code == 404


def test_ack_close_reopen_and_audit(incident_client):
    with incident_client.session_factory() as session:
        incident_id = _incident(session).id
    ack = incident_client.post(
        f"/v1/incidents/{incident_id}/ack",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"
    close = incident_client.post(
        f"/v1/incidents/{incident_id}/close",
        headers={"X-Tenant-Id": "t1"},
    )
    assert close.json()["status"] == "closed"
    reopen = incident_client.post(
        f"/v1/incidents/{incident_id}/reopen",
        headers={"X-Tenant-Id": "t1"},
    )
    assert reopen.json()["status"] == "open"
    invalid = incident_client.post(
        f"/v1/incidents/{incident_id}/reopen",
        headers={"X-Tenant-Id": "t1"},
    )
    assert invalid.status_code == 409
    with incident_client.session_factory() as session:
        actions = [row.action for row in session.query(AuditLog)]
        assert actions.count("incident.status_changed") == 3
        deliveries = session.query(NotificationDelivery).all()
        assert len(deliveries) == 3
        assert len({row.event for row in deliveries}) == 3