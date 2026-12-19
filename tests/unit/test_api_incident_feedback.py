# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_incident_feedback.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 反馈闭环 API 测试：提交、查询、脱敏、审计与租户/状态校验
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident, IncidentFeedback

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


@pytest.fixture
def feedback_client(session_factory):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        client.session_factory = session_factory
        yield client


def _incident(session, *, tenant="t1", report=None) -> Incident:
    incident = Incident(
        tenant_id=tenant,
        fingerprint="f" * 40,
        title="HighErrorRate payment-api",
        service="payment-api",
        status="analyzed",
        severity="warning",
        window_start=NOW,
        window_end=NOW,
        last_seen_at=NOW,
        report=report,
    )
    session.add(incident)
    session.commit()
    return incident


def test_submit_and_list_feedback_redacts_and_audits(feedback_client):
    with feedback_client.session_factory() as session:
        incident = _incident(
            session, report={"summary": "s", "needs_human": False}
        )
        incident_id = incident.id
    response = feedback_client.post(
        f"/v1/incidents/{incident_id}/feedback",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
        json={
            "rating": "correct",
            "comment": "根因准确，联系 e@f.com",
        },
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["incident_id"] == incident_id
    assert payload["rating"] == "correct"
    assert payload["comment"] == "根因准确，联系 [REDACTED:email]"
    assert payload["actor"] == "alice"
    assert payload["id"]

    with feedback_client.session_factory() as session:
        row = session.query(IncidentFeedback).one()
        assert row.rating == "correct"
        assert row.comment == "根因准确，联系 [REDACTED:email]"
        audit = (
            session.query(AuditLog)
            .filter_by(action="incident.feedback_submitted")
            .one()
        )
        assert audit.detail["rating"] == "correct"
        assert "e@f.com" not in audit.detail["comment"]
        assert audit.actor == "alice"

    listed = feedback_client.get(
        f"/v1/incidents/{incident_id}/feedback",
        headers={"X-Tenant-Id": "t1"},
    )
    assert listed.status_code == 200
    entries = listed.json()["feedback"]
    assert len(entries) == 1
    assert entries[0]["rating"] == "correct"
    assert entries[0]["comment"] == "根因准确，联系 [REDACTED:email]"

    assert (
        feedback_client.get(
            f"/v1/incidents/{incident_id}/feedback",
            headers={"X-Tenant-Id": "t2"},
        ).status_code
        == 404
    )
    assert (
        feedback_client.post(
            f"/v1/incidents/{incident_id}/feedback",
            headers={"X-Tenant-Id": "t2"},
            json={"rating": "correct"},
        ).status_code
        == 404
    )


def test_feedback_requires_report_and_valid_rating(feedback_client):
    with feedback_client.session_factory() as session:
        no_report = _incident(session, report=None)
        with_report = _incident(session, report={"summary": "s"})
        no_report_id = no_report.id
        with_report_id = with_report.id

    assert (
        feedback_client.post(
            f"/v1/incidents/{no_report_id}/feedback",
            headers={"X-Tenant-Id": "t1"},
            json={"rating": "correct"},
        ).status_code
        == 409
    )
    assert (
        feedback_client.post(
            f"/v1/incidents/{with_report_id}/feedback",
            headers={"X-Tenant-Id": "t1"},
            json={"rating": "maybe"},
        ).status_code
        == 422
    )
    assert (
        feedback_client.post(
            f"/v1/incidents/{with_report_id}/feedback",
            headers={"X-Tenant-Id": "t1"},
            json={"rating": "wrong", "comment": "x" * 2001},
        ).status_code
        == 422
    )
    assert (
        feedback_client.get(
            "/v1/incidents/missing-id/feedback",
            headers={"X-Tenant-Id": "t1"},
        ).status_code
        == 404
    )
