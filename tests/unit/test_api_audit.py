# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_audit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 审计查询 API 测试：过滤与租户隔离
"""

from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.observability.audit import record_audit
from logagent.storage.db import get_db


def test_audit_query_filters_and_tenant_isolation(session_factory):
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with session_factory() as session:
        record_audit(
            session,
            tenant_id="t1",
            actor="webhook",
            action="alert.received",
            resource_type="alert",
            resource_id="a1",
            detail={"x": 1},
        )
        record_audit(
            session,
            tenant_id="t1",
            actor="alice",
            action="incident.created",
            resource_type="incident",
            resource_id="i1",
        )
        record_audit(
            session, tenant_id="t2", actor="bob", action="alert.received"
        )
        session.commit()

    with TestClient(app) as client:
        response = client.get("/v1/audit", headers={"X-Tenant-Id": "t1"})
        assert response.status_code == 200
        rows = response.json()["entries"]
        assert {row["action"] for row in rows} == {
            "alert.received",
            "incident.created",
        }
        filtered = client.get(
            "/v1/audit?action=alert.received", headers={"X-Tenant-Id": "t1"}
        )
        assert [
            row["resource_id"] for row in filtered.json()["entries"]
        ] == ["a1"]
        other = client.get("/v1/audit", headers={"X-Tenant-Id": "t2"})
        assert [row["actor"] for row in other.json()["entries"]] == ["bob"]