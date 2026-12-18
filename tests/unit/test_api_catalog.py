# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_catalog.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录 API 测试：同步、列出、部署更新、审计与租户隔离
"""

from __future__ import annotations

import pytest
import yaml
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import catalog as catalog_routes
from logagent.config import Settings
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Service


@pytest.fixture
def catalog_client(session_factory, monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None, catalog_dir=str(tmp_path / "catalog")
    )
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(catalog_routes, "get_settings", lambda: settings)
    with TestClient(app) as client:
        yield client


def _write_service(tmp_path, **over):
    tenant_dir = tmp_path / "catalog" / "t1"
    tenant_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "service": "payment-api",
        "team": "pay",
        "repos": [
            {
                "provider": "gitlab",
                "project": "pay/payment-api",
                "language": "java",
            }
        ],
        "log_sources": ["loki_prod"],
        "deploys": {"prod": {"commit": "abc1234", "by": "ci"}},
        "owners": ["@pay-team"],
    }
    data.update(over)
    (tenant_dir / "payment.yaml").write_text(
        yaml.safe_dump(data), encoding="utf-8"
    )


def test_sync_list_and_update_deploy_tenant_isolated(
    catalog_client, session_factory, tmp_path
):
    _write_service(tmp_path)
    headers = {"X-Tenant-Id": "t1", "X-Actor": "alice"}

    synced = catalog_client.post("/v1/catalog/sync", headers=headers)
    assert synced.status_code == 200
    assert synced.json()["created"] == 1

    listed = catalog_client.get("/v1/catalog/services", headers=headers)
    assert [s["service"] for s in listed.json()["services"]] == [
        "payment-api"
    ]
    assert (
        listed.json()["services"][0]["deploys"]["prod"]["commit"]
        == "abc1234"
    )
    assert (
        catalog_client.get(
            "/v1/catalog/services", headers={"X-Tenant-Id": "t2"}
        ).json()["services"]
        == []
    )

    updated = catalog_client.put(
        "/v1/catalog/services/payment-api/deploys/prod",
        headers=headers,
        json={"commit": "def5678", "by": "bob"},
    )
    assert updated.status_code == 200
    assert updated.json()["deploy"]["commit"] == "def5678"
    assert (
        catalog_client.put(
            "/v1/catalog/services/nope/deploys/prod",
            headers=headers,
            json={"commit": "def5678"},
        ).status_code
        == 404
    )
    assert (
        catalog_client.put(
            "/v1/catalog/services/payment-api/deploys/prod",
            headers={"X-Tenant-Id": "t2"},
            json={"commit": "def5678"},
        ).status_code
        == 404
    )
    assert (
        catalog_client.put(
            "/v1/catalog/services/payment-api/deploys/prod",
            headers=headers,
            json={"commit": "bad"},
        ).status_code
        == 422
    )
    with session_factory() as session:
        actions = [
            row.action
            for row in session.query(AuditLog).filter_by(tenant_id="t1")
        ]
        assert "catalog.synced" in actions
        assert "catalog.deploy_updated" in actions


def test_sync_invalid_yaml_returns_400_with_errors(
    catalog_client, tmp_path
):
    tenant_dir = tmp_path / "catalog" / "t1"
    tenant_dir.mkdir(parents=True)
    (tenant_dir / "bad.yaml").write_text(
        "service: [unclosed", encoding="utf-8"
    )
    resp = catalog_client.post(
        "/v1/catalog/sync", headers={"X-Tenant-Id": "t1"}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["errors"]


def test_list_include_inactive_flag(catalog_client, session_factory, tmp_path):
    _write_service(tmp_path)
    headers = {"X-Tenant-Id": "t1"}
    assert catalog_client.post("/v1/catalog/sync", headers=headers).status_code == 200
    with session_factory() as session:
        row = session.query(Service).filter_by(tenant_id="t1").one()
        row.is_active = False
        session.commit()
    assert catalog_client.get(
        "/v1/catalog/services", headers=headers
    ).json()["services"] == []
    listed = catalog_client.get(
        "/v1/catalog/services?include_inactive=true", headers=headers
    ).json()["services"]
    assert len(listed) == 1 and listed[0]["is_active"] is False
