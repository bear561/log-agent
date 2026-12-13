# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_alert_loop_e2e.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : P2 端到端验收：重复告警单事故、审计可查
"""

import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import alerts as alerts_module
from logagent.config import get_settings
from logagent.security.signing import compute_signature
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident


def _body(name="HighErrorRate"):
    return json.dumps(
        {
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": name,
                        "service": "payment-api",
                        "severity": "critical",
                    },
                    "annotations": {},
                    "startsAt": "2026-12-13T11:50:00Z",
                }
            ]
        }
    ).encode()


def _headers(body, idem=None):
    ts = str(int(datetime.now(UTC).timestamp()))
    headers = {
        "X-Logagent-Timestamp": ts,
        "X-Logagent-Signature": compute_signature("hook-secret", ts, body),
    }
    if idem:
        headers["X-Logagent-Idempotency-Key"] = idem
    return headers


def test_five_duplicate_alerts_one_incident_and_audit(
    session_factory, monkeypatch
):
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

    monkeypatch.setattr(alerts_module, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    monkeypatch.setattr(get_settings(), "alert_storm_threshold", 20)

    body = _body()
    with TestClient(app) as client:
        for i in range(5):
            response = client.post(
                "/v1/alerts/alertmanager",
                content=body,
                headers=_headers(body, f"evt-{i}"),
            )
            assert response.status_code == 202
        with session_factory() as session:
            incident = session.query(Incident).one()
            assert incident.occurrence_count == 5
            actions = [row.action for row in session.query(AuditLog)]
            assert actions.count("incident.created") == 1
            assert actions.count("alert.deduped") == 4

        audit = client.get("/v1/audit?action=incident.created")
        assert audit.status_code == 200
        assert len(audit.json()["entries"]) == 1