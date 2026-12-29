# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_incidents_analysis.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P4 API 测试：告警分析触发/人工复核接口与告警入库自动分析入队
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import alerts as alerts_module
from logagent.api.routes import incidents as incidents_module
from logagent.config import get_settings
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


@pytest.fixture
def incidents_client(session_factory, monkeypatch):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    jobs: list[tuple] = []

    async def fake_enqueue(function, *args, job_id=None):
        jobs.append((function, args, job_id))

    monkeypatch.setattr(incidents_module, "enqueue_job", fake_enqueue)
    with TestClient(app) as client:
        client.session_factory = session_factory
        client.jobs = jobs
        yield client


def _incident(
    session,
    *,
    tenant="t1",
    status="open",
    report=None,
    severity="warning",
):
    incident = Incident(
        tenant_id=tenant,
        fingerprint="f" * 40,
        title="HighErrorRate payment-api",
        service="payment-api",
        status=status,
        severity=severity,
        window_start=NOW,
        window_end=NOW,
        last_seen_at=NOW,
        report=report,
    )
    session.add(incident)
    session.commit()
    return incident


def test_analyze_endpoint_transitions_enqueues_and_is_tenant_scoped(
    incidents_client,
):
    with incidents_client.session_factory() as session:
        incident = _incident(session, status="open")
        closed = _incident(session, status="closed")
        incident_id = incident.id
        closed_id = closed.id

    response = incidents_client.post(
        f"/v1/incidents/{incident_id}/analyze",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
    )
    assert response.status_code == 202
    payload = response.json()
    assert payload == {
        "incident_id": incident_id,
        "status": "analyzing",
        "queued": True,
    }
    jobs = incidents_client.jobs
    assert jobs and jobs[-1][0] == "analyze_incident"
    assert jobs[-1][1] == ("t1", incident_id)

    with incidents_client.session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None and row.status == "analyzing"
        audits = [
            entry.action
            for entry in session.query(AuditLog).filter(
                AuditLog.resource_id == incident_id
            )
        ]
        assert "incident.analyze_requested" in audits

    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/analyze",
            headers={"X-Tenant-Id": "t1"},
        ).status_code
        == 409
    )
    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/analyze",
            headers={"X-Tenant-Id": "t2"},
        ).status_code
        == 404
    )
    assert (
        incidents_client.post(
            f"/v1/incidents/{closed_id}/analyze",
            headers={"X-Tenant-Id": "t1"},
        ).status_code
        == 409
    )


def test_analyze_enqueue_failure_reports_queued_false(
    incidents_client, monkeypatch
):
    with incidents_client.session_factory() as session:
        incident_id = _incident(session, status="open").id

    async def failing_enqueue(*args, **kwargs):
        raise RuntimeError("redis down")

    monkeypatch.setattr(incidents_module, "enqueue_job", failing_enqueue)
    response = incidents_client.post(
        f"/v1/incidents/{incident_id}/analyze",
        headers={"X-Tenant-Id": "t1"},
    )
    assert response.status_code == 202
    assert response.json()["queued"] is False
    with incidents_client.session_factory() as session:
        assert session.get(Incident, incident_id).status == "analyzing"


def test_analyze_force_discards_pending_review_and_requeues(
    incidents_client,
):
    """待人工确认卡死时，force=true 丢弃草稿并重跑；默认仍拒绝并发重跑。"""
    report = {"needs_human": True, "summary": "draft"}
    with incidents_client.session_factory() as session:
        incident_id = _incident(
            session, status="analyzing", report=report
        ).id

    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/analyze",
            headers={"X-Tenant-Id": "t1"},
        ).status_code
        == 409
    )

    response = incidents_client.post(
        f"/v1/incidents/{incident_id}/analyze?force=true",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
    )
    assert response.status_code == 202
    assert response.json() == {
        "incident_id": incident_id,
        "status": "analyzing",
        "queued": True,
    }
    jobs = incidents_client.jobs
    assert jobs[-1][0] == "analyze_incident"
    assert jobs[-1][1] == ("t1", incident_id)

    with incidents_client.session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None and row.status == "analyzing"
        # 草稿内容保留，但不再可被 /review 恢复（重跑会删除检查点线程）。
        assert row.report["summary"] == "draft"
        assert row.report["needs_human"] is False
        audits = (
            session.query(AuditLog)
            .filter(AuditLog.action == "incident.analyze_requested")
            .all()
        )
        assert audits[-1].detail["force"] is True
        assert audits[-1].detail["discarded_pending_review"] is True

    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/review",
            headers={"X-Tenant-Id": "t1"},
            json={"decision": "approved"},
        ).status_code
        == 409
    )


def test_analyze_force_requeues_failed_analysis_but_not_closed(
    incidents_client,
):
    """分析任务失败后卡在 analyzing：force 可重跑；已关闭事故仍拒绝。"""
    with incidents_client.session_factory() as session:
        stuck = _incident(session, status="analyzing", report=None)
        closed = _incident(session, status="closed")
        ids = (stuck.id, closed.id)

    stuck_id, closed_id = ids
    response = incidents_client.post(
        f"/v1/incidents/{stuck_id}/analyze?force=true",
        headers={"X-Tenant-Id": "t1"},
    )
    assert response.status_code == 202
    assert response.json()["queued"] is True

    assert (
        incidents_client.post(
            f"/v1/incidents/{closed_id}/analyze?force=true",
            headers={"X-Tenant-Id": "t1"},
        ).status_code
        == 409
    )

    with incidents_client.session_factory() as session:
        audits = (
            session.query(AuditLog)
            .filter(AuditLog.action == "incident.analyze_requested")
            .all()
        )
        assert audits[-1].detail["force"] is True
        assert audits[-1].detail["discarded_pending_review"] is False


def test_review_endpoint_validates_state_and_enqueues_resume(incidents_client):
    report = {"needs_human": True, "summary": "draft"}
    with incidents_client.session_factory() as session:
        analyzing = _incident(
            session, status="analyzing", report=report
        )
        open_row = _incident(session, status="open", report=report)
        no_review = _incident(
            session, status="analyzing", report={"needs_human": False}
        )
        ids = (analyzing.id, open_row.id, no_review.id)

    incident_id, open_id, no_review_id = ids
    response = incidents_client.post(
        f"/v1/incidents/{incident_id}/review",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
        json={"decision": "approved", "comment": "确认 e@f.com"},
    )
    assert response.status_code == 202
    assert response.json() == {
        "incident_id": incident_id,
        "decision": "approved",
        "queued": True,
    }
    jobs = incidents_client.jobs
    assert jobs[-1][0] == "resume_incident_review"
    assert jobs[-1][1] == (
        "t1",
        incident_id,
        "approved",
        "确认 [REDACTED:email]",
    )
    with incidents_client.session_factory() as session:
        audits = [
            entry
            for entry in session.query(AuditLog).filter(
                AuditLog.action == "incident.review_submitted"
            )
        ]
        assert len(audits) == 1
        assert audits[0].detail["decision"] == "approved"
        assert "e@f.com" not in audits[0].detail["comment"]

    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/review",
            headers={"X-Tenant-Id": "t2"},
            json={"decision": "approved"},
        ).status_code
        == 404
    )
    assert (
        incidents_client.post(
            f"/v1/incidents/{open_id}/review",
            headers={"X-Tenant-Id": "t1"},
            json={"decision": "approved"},
        ).status_code
        == 409
    )
    assert (
        incidents_client.post(
            f"/v1/incidents/{no_review_id}/review",
            headers={"X-Tenant-Id": "t1"},
            json={"decision": "approved"},
        ).status_code
        == 409
    )
    assert (
        incidents_client.post(
            f"/v1/incidents/{incident_id}/review",
            headers={"X-Tenant-Id": "t1"},
            json={"decision": "maybe"},
        ).status_code
        == 422
    )


def _alert_body(name: str = "HighErrorRate") -> bytes:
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
                    "annotations": {"summary": "payment timeout"},
                    "startsAt": "2026-12-19T11:50:00Z",
                }
            ]
        }
    ).encode()


@pytest.fixture
def alerts_client(session_factory, monkeypatch):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    jobs: list[tuple] = []

    async def fake_enqueue(function, *args, job_id=None):
        jobs.append((function, args, job_id))

    monkeypatch.setattr(alerts_module, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(alerts_module, "allow_alert", lambda tenant: True)
    with TestClient(app) as client:
        client.session_factory = session_factory
        client.jobs = jobs
        yield client


def test_alert_ingest_enqueues_analysis_only_when_llm_configured(
    alerts_client, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_secret", None)
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_model", "m")
    body = _alert_body("HighErrorRate")
    response = alerts_client.post(
        "/v1/alerts/alertmanager",
        content=body,
        headers={"X-Tenant-Id": "t1"},
    )
    assert response.status_code == 202
    incident_id = response.json()["results"][0]["incident_id"]
    jobs = alerts_client.jobs
    assert any(job[0] == "deliver_notification" for job in jobs)
    analysis_jobs = [job for job in jobs if job[0] == "analyze_incident"]
    assert len(analysis_jobs) == 1
    assert analysis_jobs[0][1] == ("t1", incident_id)

    alerts_client.jobs.clear()
    monkeypatch.setattr(settings, "llm_api_key", None)
    monkeypatch.setattr(settings, "llm_model", None)
    body2 = _alert_body("SecondAlert")
    second = alerts_client.post(
        "/v1/alerts/alertmanager",
        content=body2,
        headers={"X-Tenant-Id": "t1"},
    )
    assert second.status_code == 202
    assert not any(
        job[0] == "analyze_incident" for job in alerts_client.jobs
    )
