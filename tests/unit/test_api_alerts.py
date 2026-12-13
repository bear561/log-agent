# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_alerts.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警 Webhook API 测试：HMAC、幂等、限制与审计
"""

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import alerts as alerts_module
from logagent.api.routes.alerts import _declared_too_large
from logagent.config import get_settings
from logagent.security.signing import compute_signature
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident


@pytest.fixture
def alert_client(session_factory, monkeypatch):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    enqueued: list[tuple] = []

    async def fake_enqueue(function, *args, job_id=None):
        enqueued.append((function, args, job_id))

    monkeypatch.setattr(alerts_module, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(alerts_module, "allow_alert", lambda tenant: True)
    with TestClient(app) as client:
        client.session_factory = session_factory
        client.enqueued = enqueued
        yield client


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


def _signed(body, secret="hook-secret", timestamp=None):
    ts = timestamp or str(int(datetime.now(UTC).timestamp()))
    return {
        "X-Logagent-Timestamp": ts,
        "X-Logagent-Signature": compute_signature(secret, ts, body),
    }


def test_alert_webhook_creates_incident(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    response = alert_client.post(
        "/v1/alerts/alertmanager", content=body, headers=_signed(body)
    )
    assert response.status_code == 202
    payload = response.json()
    assert payload["results"][0]["decision"] == "created"
    assert alert_client.enqueued[0][0] == "deliver_notification"


def test_duplicate_delivery_is_replay(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    headers = {**_signed(body), "X-Logagent-Idempotency-Key": "evt-1"}
    first = alert_client.post(
        "/v1/alerts/alertmanager", content=body, headers=headers
    )
    second = alert_client.post(
        "/v1/alerts/alertmanager", content=body, headers=headers
    )
    assert first.status_code == second.status_code == 202
    assert second.json()["results"][0]["decision"] == "replay"


def test_bad_signature_and_stale_timestamp_are_rejected(
    alert_client, monkeypatch
):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    bad = alert_client.post(
        "/v1/alerts/alertmanager",
        content=body,
        headers={
            "X-Logagent-Timestamp": "1",
            "X-Logagent-Signature": "sha256=bad",
        },
    )
    assert bad.status_code == 401
    stale_ts = str(int(datetime.now(UTC).timestamp()) - 10_000)
    stale = alert_client.post(
        "/v1/alerts/alertmanager",
        content=body,
        headers=_signed(body, timestamp=stale_ts),
    )
    assert stale.status_code == 401
    with alert_client.session_factory() as session:
        assert session.query(Incident).count() == 0


def test_prod_without_secret_fails_closed(alert_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_secret", None)
    monkeypatch.setattr(settings, "environment", "prod")
    response = alert_client.post("/v1/alerts/generic", content=b"{}")
    assert response.status_code == 503


def test_declared_content_length_is_checked_before_buffering():
    assert _declared_too_large("11", 10) is True
    assert _declared_too_large("10", 10) is False
    assert _declared_too_large("not-a-number", 10) is False
    assert _declared_too_large(None, 10) is False


def test_oversized_body_and_invalid_provider(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_max_body_bytes", 10)
    response = alert_client.post(
        "/v1/alerts/generic", content=_body(), headers=_signed(_body())
    )
    assert response.status_code == 413
    monkeypatch.setattr(settings, "webhook_max_body_bytes", 1_048_576)
    body = _body()
    response = alert_client.post(
        "/v1/alerts/pagerduty", content=body, headers=_signed(body)
    )
    assert response.status_code == 400


def test_rate_limited_tenant_gets_429_without_writes(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    monkeypatch.setattr(alerts_module, "allow_alert", lambda tenant: False)
    response = alert_client.post(
        "/v1/alerts/generic", content=_body(), headers=_signed(_body())
    )
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    with alert_client.session_factory() as session:
        assert session.query(Incident).count() == 0


def test_signature_skipped_in_dev_is_audited(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", None)
    monkeypatch.setattr(get_settings(), "environment", "dev")
    response = alert_client.post("/v1/alerts/generic", content=_body())
    assert response.status_code == 202
    with alert_client.session_factory() as session:
        actions = {row.action for row in session.query(AuditLog)}
        assert "webhook.signature_skipped" in actions