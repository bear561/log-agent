# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p7c_case_feedback.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : P7c 反馈写回 Case Memory 测试：写回、检索、抑制、租户隔离与 API 审计
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.config import Settings
from logagent.knowledge.cases import search_cases
from logagent.knowledge.feedback import apply_feedback_to_case_memory
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident, KnowledgeCase

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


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


def _incident(
    session,
    *,
    tenant="t1",
    title="HighTimeout payment-api",
    service="payment-api",
    report=None,
) -> Incident:
    incident = Incident(
        tenant_id=tenant,
        fingerprint="f" * 40,
        title=title,
        service=service,
        status="analyzed",
        severity="warning",
        window_start=NOW,
        window_end=NOW,
        last_seen_at=NOW,
        report=report
        if report is not None
        else {
            "summary": "bank gateway timeout in charge; contact a@b.com",
            "hypotheses": [
                {
                    "id": "h1",
                    "title": "charge timeout",
                    "mechanism": "bank gateway timeout [ev-0001]",
                }
            ],
            "suggested_actions": [
                "open circuit breaker for bank gateway"
            ],
        },
    )
    session.add(incident)
    session.commit()
    return incident


def _settings() -> Settings:
    return Settings(_env_file=None, environment="test")


def test_feedback_correct_and_partial_writes_curated_case_memory(
    session_factory,
):
    with session_factory() as session:
        incident = _incident(session)
        action = apply_feedback_to_case_memory(
            session,
            incident,
            rating="correct",
            comment="root cause accurate, contact e@f.com",
            actor="alice",
        )
        session.commit()
        assert action == "stored"
        row = session.query(KnowledgeCase).one()
        assert row.status == "active"
        assert row.feedback_rating == "correct"
        assert row.tenant_id == "t1"
        assert row.root_cause == (
            "charge timeout: bank gateway timeout [ev-0001]"
        )
        assert "open circuit breaker" in row.resolution
        assert "e@f.com" not in (row.feedback_comment or "")
        assert "[REDACTED:email]" in (row.feedback_comment or "")

        hits = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="charge timeout",
            service="payment-api",
            embedder=None,
        )
        assert len(hits) == 1
        hit = hits[0]
        assert hit.incident_id == incident.id
        assert hit.curated is True
        assert hit.rating == "correct"
        assert "a@b.com" not in hit.excerpt
        assert "e@f.com" not in hit.excerpt
        assert "[REDACTED:email]" in hit.excerpt

        updated = apply_feedback_to_case_memory(
            session,
            incident,
            rating="partial",
            comment="also verify retry budget",
            actor="bob",
        )
        session.commit()
        assert updated == "updated"
        assert session.query(KnowledgeCase).count() == 1
        partial_hits = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="retry budget",
            embedder=None,
        )
        assert partial_hits and partial_hits[0].rating == "partial"
        assert partial_hits[0].curated is True
        assert search_cases(
            session,
            _settings(),
            tenant_id="t2",
            query="retry budget",
            embedder=None,
        ) == []
        assert search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="retry budget",
            service="other-api",
            embedder=None,
        ) == []


def test_feedback_wrong_rejects_case_and_suppresses_legacy(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        action = apply_feedback_to_case_memory(
            session,
            incident,
            rating="wrong",
            comment="this root cause is wrong",
            actor="alice",
        )
        session.commit()
        assert action == "rejected"
        row = session.query(KnowledgeCase).one()
        assert row.status == "rejected"
        assert row.feedback_rating == "wrong"
        assert search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="bank gateway timeout",
            embedder=None,
        ) == []

        restored = apply_feedback_to_case_memory(
            session,
            incident,
            rating="correct",
            comment="re-checked, confirmed",
            actor="bob",
        )
        session.commit()
        assert restored == "updated"
        row = session.query(KnowledgeCase).one()
        assert row.status == "active"
        matches = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="bank gateway timeout",
            embedder=None,
        )
        assert matches and matches[0].curated is True
        assert matches[0].rating == "correct"

        # 另一条事故被直接判错也创建 rejected 记录并抑制旧报告回退命中
        other = _incident(session, title="Other timeout")
        rejected = apply_feedback_to_case_memory(
            session,
            other,
            rating="wrong",
            comment=None,
            actor="carol",
        )
        session.commit()
        assert rejected == "rejected"
        hits = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="bank gateway timeout",
            embedder=None,
        )
        assert [hit.incident_id for hit in hits] == [incident.id]


def test_feedback_api_writes_case_memory_and_audit(feedback_client):
    with feedback_client.session_factory() as session:
        first = _incident(session)
        second = _incident(session, title="Second timeout")
        first_id, second_id = first.id, second.id

    response = feedback_client.post(
        f"/v1/incidents/{first_id}/feedback",
        headers={"X-Tenant-Id": "t1", "X-Actor": "alice"},
        json={"rating": "correct", "comment": "confirmed bank timeout"},
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["case_memory"] == "stored"
    assert payload["rating"] == "correct"

    rejected = feedback_client.post(
        f"/v1/incidents/{second_id}/feedback",
        headers={"X-Tenant-Id": "t1", "X-Actor": "bob"},
        json={"rating": "wrong"},
    )
    assert rejected.status_code == 201
    assert rejected.json()["case_memory"] == "rejected"

    with feedback_client.session_factory() as session:
        rows = (
            session.query(KnowledgeCase)
            .order_by(KnowledgeCase.feedback_rating)
            .all()
        )
        assert len(rows) == 2
        assert {row.incident_id for row in rows} == {
            first_id,
            second_id,
        }
        audits = (
            session.query(AuditLog)
            .filter_by(action="incident.feedback_submitted")
            .order_by(AuditLog.created_at)
            .all()
        )
        assert [entry.detail["case_memory"] for entry in audits] == [
            "stored",
            "rejected",
        ]
        hits = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="bank gateway timeout",
            embedder=None,
        )
        assert [hit.incident_id for hit in hits] == [first_id]
        assert hits[0].curated is True
        assert "confirmed bank timeout" in hits[0].excerpt

        # 未反馈的历史事故仍可由旧报告检索到
        third = _incident(session, title="Legacy coupon timeout")
        session.commit()
        legacy_query = search_cases(
            session,
            _settings(),
            tenant_id="t1",
            query="legacy coupon timeout",
            embedder=None,
        )
        legacy = next(
            hit for hit in legacy_query if hit.incident_id == third.id
        )
        assert legacy.curated is False
        assert legacy.rating is None
