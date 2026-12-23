# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_admin_api.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : 管理端 API 测试：日志源配置 CRUD/测试、服务目录编辑同步与仓库索引状态
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import admin as admin_routes
from logagent.config import Settings
from logagent.models.log import LogQuery
from logagent.sources import build_registry
from logagent.storage.db import get_db
from logagent.storage.models import (
    AuditLog,
    LogSourceConfig,
    RepoCommit,
    Service,
)

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


@pytest.fixture
def admin_client(session_factory, tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        environment="test",
        fake_source_enabled=True,
        file_source_path=None,
        catalog_dir=str(tmp_path / "catalog"),
        repo_cache_dir=str(tmp_path / "repos"),
        embedding_provider="none",
    )
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(
        admin_routes, "get_settings", lambda: settings
    )
    with TestClient(app) as client:
        client.session_factory = session_factory  # type: ignore[attr-defined]
        client.settings = settings  # type: ignore[attr-defined]
        yield client


def _headers(tenant: str = "t1", actor: str = "alice") -> dict[str, str]:
    return {"X-Tenant-Id": tenant, "X-Actor": actor}


def test_source_crud_registry_immediate_effect_and_secret_masking(
    admin_client, tmp_path, session_factory
):
    log_path = tmp_path / "app.log"
    log_path.write_text(
        "2026-12-23T10:00:00Z ERROR payment failed timeout\n",
        encoding="utf-8",
    )
    payload = {
        "name": "local-app",
        "kind": "file",
        "enabled": True,
        "config": {
            "path": str(log_path),
            "default_service": "local-dev",
        },
    }
    created = admin_client.post(
        "/v1/admin/sources", headers=_headers(), json=payload
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "local-app"
    assert body["kind"] == "file"
    assert body["config"]["path"] == str(log_path)
    assert body["config"]["default_service"] == "local-dev"

    listed = admin_client.get(
        "/v1/admin/sources", headers=_headers()
    )
    assert listed.status_code == 200
    data = listed.json()
    assert [item["name"] for item in data["sources"]] == ["local-app"]
    registered = {item["name"]: item for item in data["registered"]}
    assert registered["local-app"]["origin"] == "config"
    assert registered["fake"]["origin"] == "env"

    # 写入后无需重启：下一次运行按租户读取配置即可生效
    with session_factory() as session:
        rows = (
            session.query(LogSourceConfig)
            .filter(LogSourceConfig.tenant_id == "t1")
            .all()
        )
    registry = build_registry(
        admin_client.settings, source_configs=rows, tenant_id="t1"
    )
    source = registry.get("local-app")
    query = LogQuery(
        services=["local-dev"],
        levels=["error"],
        keywords=["payment"],
        start=NOW - timedelta(hours=4),
        end=NOW,
        limit=10,
    )
    events = asyncio.run(source.search(query))
    assert len(events) == 1
    assert events[0].service == "local-dev"
    assert "payment failed" in events[0].message

    # 其他租户看不到该配置
    other = admin_client.get(
        "/v1/admin/sources", headers=_headers("t2")
    )
    assert other.json()["sources"] == []
    assert {item["name"] for item in other.json()["registered"]} == {"fake"}
    assert (
        admin_client.delete(
            f"/v1/admin/sources/{body['id']}", headers=_headers("t2")
        ).status_code
        == 404
    )

    # 测试连接
    tested = admin_client.post(
        "/v1/admin/sources/test",
        headers=_headers(),
        json={
            "id": body["id"],
            "name": "local-app",
            "kind": "file",
            "config": {"path": str(log_path)},
        },
    )
    assert tested.status_code == 200
    assert tested.json()["healthy"] is True
    missing = admin_client.post(
        "/v1/admin/sources/test",
        headers=_headers(),
        json={
            "name": "missing-file",
            "kind": "file",
            "config": {"path": str(tmp_path / "nope.log")},
        },
    )
    assert missing.status_code == 200
    assert missing.json()["healthy"] is False

    # 重名与保留名、非法配置
    assert (
        admin_client.post(
            "/v1/admin/sources", headers=_headers(), json=payload
        ).status_code
        == 409
    )
    assert (
        admin_client.post(
            "/v1/admin/sources",
            headers=_headers(),
            json={
                "name": "file",
                "kind": "file",
                "config": {"path": str(log_path)},
            },
        ).status_code
        == 400
    )
    bad = admin_client.post(
        "/v1/admin/sources",
        headers=_headers(),
        json={
            "name": "bad-loki",
            "kind": "loki",
            "config": {
                "base_url": "ftp://loki:3100",
                "token": "SECRET_TOKEN_SHOULD_NOT_ECHO",
            },
        },
    )
    assert bad.status_code == 400
    assert "SECRET_TOKEN_SHOULD_NOT_ECHO" not in bad.text

    # 更新 Loki：留空密钥保留旧值，响应不返回密钥
    loki = admin_client.post(
        "/v1/admin/sources",
        headers=_headers(),
        json={
            "name": "loki-prod",
            "kind": "loki",
            "config": {
                "base_url": "http://loki:3100",
                "token": "secret-loki-token",
            },
        },
    )
    assert loki.status_code == 201
    loki_body = loki.json()
    assert "secret-loki-token" not in loki.text
    assert loki_body["config"]["token_configured"] is True
    updated = admin_client.put(
        f"/v1/admin/sources/{loki_body['id']}",
        headers=_headers(),
        json={
            "name": "loki-prod",
            "kind": "loki",
            "enabled": False,
            "config": {"base_url": "http://loki2:3100", "token": ""},
        },
    )
    assert updated.status_code == 200
    assert "secret-loki-token" not in updated.text
    assert updated.json()["enabled"] is False
    assert updated.json()["config"]["token_configured"] is True
    with session_factory() as session:
        row = session.get(LogSourceConfig, loki_body["id"])
        assert row is not None
        assert row.config["token"] == "secret-loki-token"
        assert row.config["base_url"] == "http://loki2:3100"

    deleted = admin_client.delete(
        f"/v1/admin/sources/{body['id']}", headers=_headers()
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    with session_factory() as session:
        actions = [
            row.action
            for row in session.query(AuditLog)
            .filter(AuditLog.resource_type == "log_source")
            .all()
        ]
        assert "source.created" in actions
        assert "source.updated" in actions
        assert "source.deleted" in actions


def test_service_catalog_ui_crud_sync_and_tenant_scope(
    admin_client, tmp_path, session_factory
):
    payload = {
        "service": "payment-api",
        "team": "pay",
        "repos": [
            {
                "provider": "generic",
                "project": "local/payment-api",
                "url": "file:///tmp/payment.git",
                "path_prefix": "",
                "language": "python",
            }
        ],
        "log_sources": ["local-app"],
        "deploys": {
            "prod": {
                "commit": "abcdef1",
                "deployed_at": "2026-12-23T10:00:00Z",
                "by": "dev",
            }
        },
        "owners": ["@payment-team"],
    }
    saved = admin_client.put(
        "/v1/admin/services/payment-api",
        headers=_headers(),
        json=payload,
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["created"] is True
    assert body["service"]["service"] == "payment-api"
    assert body["report"]["created"] == 1
    assert body["report"]["repos_upserted"] == 1

    catalog_file = tmp_path / "catalog" / "t1" / "payment-api.yaml"
    assert catalog_file.is_file()
    on_disk = yaml.safe_load(catalog_file.read_text(encoding="utf-8"))
    assert on_disk["service"] == "payment-api"
    assert on_disk["deploys"]["prod"]["commit"] == "abcdef1"

    listed = admin_client.get(
        "/v1/admin/services", headers=_headers()
    )
    assert listed.status_code == 200
    assert [item["service"] for item in listed.json()["services"]] == [
        "payment-api"
    ]
    with session_factory() as session:
        service = (
            session.query(Service)
            .filter_by(tenant_id="t1", name="payment-api")
            .one()
        )
        assert service.is_active is True
        assert service.entry["log_sources"] == ["local-app"]

    # 更新：复用已有 YAML 文件并同步
    payload2 = dict(payload)
    payload2["team"] = "payments-v2"
    updated = admin_client.put(
        "/v1/admin/services/payment-api",
        headers=_headers(),
        json=payload2,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["created"] is False
    assert len(
        list((tmp_path / "catalog" / "t1").glob("*.yaml"))
    ) == 1
    assert (
        admin_client.get(
            "/v1/admin/services", headers=_headers("t2")
        ).json()["services"]
        == []
    )

    # 校验错误
    assert (
        admin_client.put(
            "/v1/admin/services/order-api",
            headers=_headers(),
            json={**payload, "service": "other"},
        ).status_code
        == 400
    )
    assert (
        admin_client.get(
            "/v1/admin/services", headers=_headers("../t1")
        ).status_code
        == 400
    )
    assert (
        admin_client.put(
            "/v1/admin/services/Bad Name",
            headers=_headers(),
            json={**payload, "service": "Bad Name"},
        ).status_code
        in (400, 422)
    )

    # 同租户其他 YAML 非法时，写入失败并恢复文件
    broken = tmp_path / "catalog" / "t1" / "broken.yaml"
    broken.write_text("service: [invalid", encoding="utf-8")
    failed = admin_client.put(
        "/v1/admin/services/order-api",
        headers=_headers(),
        json={**payload, "service": "order-api"},
    )
    assert failed.status_code == 400
    assert not (
        tmp_path / "catalog" / "t1" / "order-api.yaml"
    ).exists()
    restored = yaml.safe_load(catalog_file.read_text(encoding="utf-8"))
    assert restored["team"] == "payments-v2"
    assert restored["deploys"]["prod"]["commit"] == "abcdef1"
    broken.unlink()

    deleted = admin_client.delete(
        "/v1/admin/services/payment-api", headers=_headers()
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    assert not catalog_file.exists()
    with session_factory() as session:
        service = (
            session.query(Service)
            .filter_by(tenant_id="t1", name="payment-api")
            .one()
        )
        assert service.is_active is False
        actions = [
            row.action
            for row in session.query(AuditLog)
            .filter(AuditLog.resource_type == "service")
            .all()
        ]
        assert "catalog.service_saved" in actions
        assert "catalog.service_deleted" in actions
    assert (
        admin_client.delete(
            "/v1/admin/services/payment-api", headers=_headers()
        ).status_code
        == 404
    )


def test_repo_admin_list_includes_commit_statuses_and_tenant_scoped(
    admin_client, session_factory
):
    payload = {
        "service": "payment-api",
        "repos": [
            {
                "provider": "gitlab",
                "project": "pay/payment-api",
                "language": "python",
            }
        ],
        "deploys": {"prod": {"commit": "abcdef1234"}},
    }
    assert (
        admin_client.put(
            "/v1/admin/services/payment-api",
            headers=_headers(),
            json=payload,
        ).status_code
        == 200
    )
    with session_factory() as session:
        repo = admin_client.get(
            "/v1/admin/repos", headers=_headers()
        ).json()["repos"][0]
        repo_id = repo["id"]
        session.add(
            RepoCommit(
                tenant_id="t1",
                repo_id=repo_id,
                commit="abcdef1234",
                status="ready",
                symbol_count=7,
                chunk_count=3,
                embedded_count=3,
                indexed_at=NOW,
            )
        )
        session.commit()

    repos = admin_client.get(
        "/v1/admin/repos", headers=_headers()
    ).json()["repos"]
    assert len(repos) == 1
    assert repos[0]["name"] == "pay/payment-api"
    assert repos[0]["url"] == "https://gitlab.com/pay/payment-api.git"
    assert repos[0]["commits"][0]["commit"] == "abcdef1234"
    assert repos[0]["commits"][0]["status"] == "ready"
    assert repos[0]["commits"][0]["symbol_count"] == 7
    assert (
        admin_client.get(
            "/v1/admin/repos", headers=_headers("t2")
        ).json()["repos"]
        == []
    )
