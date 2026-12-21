# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_knowledge_runbooks.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : P7c Runbook 管理 API 测试：CRUD、租户隔离、校验限制与审计
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import knowledge as knowledge_routes
from logagent.config import Settings
from logagent.knowledge.runbooks import RunbookStore, RunbookTooLargeError
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog


@pytest.fixture
def knowledge_client(session_factory, tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        environment="test",
        runbook_dir=str(tmp_path / "runbooks"),
        runbook_max_bytes=200,
        embedding_provider="none",
    )
    store = RunbookStore(settings, embedder=None)
    app = create_app()

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[knowledge_routes.get_runbook_store] = (
        lambda: store
    )
    monkeypatch.setattr(knowledge_routes, "get_settings", lambda: settings)
    with TestClient(app) as client:
        client.runbook_store = store
        client.session_factory = session_factory
        client.settings = settings
        yield client


def test_runbook_crud_tenant_isolation_and_audit(knowledge_client):
    headers_t1 = {"X-Tenant-Id": "t1", "X-Actor": "alice"}
    headers_t2 = {"X-Tenant-Id": "t2"}

    empty = knowledge_client.get(
        "/v1/knowledge/runbooks", headers=headers_t1
    )
    assert empty.status_code == 200
    assert empty.json() == {"tenant": "t1", "runbooks": []}

    content = "# Payment\n\nRetry bank gateway timeout.\n"
    created = knowledge_client.put(
        "/v1/knowledge/runbooks/payment.md",
        headers=headers_t1,
        json={"content": content},
    )
    assert created.status_code == 200
    created_payload = created.json()
    assert created_payload["created"] is True
    assert created_payload["name"] == "payment.md"
    assert created_payload["size_bytes"] == len(content.encode("utf-8"))

    listing = knowledge_client.get(
        "/v1/knowledge/runbooks", headers=headers_t1
    )
    assert [row["name"] for row in listing.json()["runbooks"]] == [
        "payment.md"
    ]

    detail = knowledge_client.get(
        "/v1/knowledge/runbooks/payment.md", headers=headers_t1
    )
    assert detail.status_code == 200
    assert detail.json()["content"] == content

    # 租户隔离
    assert (
        knowledge_client.get(
            "/v1/knowledge/runbooks/payment.md", headers=headers_t2
        ).status_code
        == 404
    )
    other_list = knowledge_client.get(
        "/v1/knowledge/runbooks", headers=headers_t2
    )
    assert other_list.json()["runbooks"] == []
    assert (
        knowledge_client.get(
            "/v1/knowledge/runbooks/payment.md",
            headers={"X-Tenant-Id": "../t1"},
        ).status_code
        == 404
    )

    updated_content = "# Payment\n\nEscalate to on-call.\n"
    updated = knowledge_client.put(
        "/v1/knowledge/runbooks/payment.md",
        headers=headers_t1,
        json={"content": updated_content},
    )
    assert updated.status_code == 200
    assert updated.json()["created"] is False
    detail = knowledge_client.get(
        "/v1/knowledge/runbooks/payment.md", headers=headers_t1
    )
    assert detail.json()["content"] == updated_content

    hits = knowledge_client.runbook_store.search(
        "t1", "escalate on-call"
    )
    assert hits and hits[0].path == "payment.md"
    assert knowledge_client.runbook_store.search(
        "t2", "escalate on-call"
    ) == []

    deleted = knowledge_client.delete(
        "/v1/knowledge/runbooks/payment.md", headers=headers_t1
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "name": "payment.md"}
    assert (
        knowledge_client.get(
            "/v1/knowledge/runbooks/payment.md", headers=headers_t1
        ).status_code
        == 404
    )
    assert (
        knowledge_client.delete(
            "/v1/knowledge/runbooks/payment.md", headers=headers_t1
        ).status_code
        == 404
    )

    with knowledge_client.session_factory() as session:
        rows = (
            session.query(AuditLog)
            .filter(AuditLog.resource_type == "runbook")
            .order_by(AuditLog.created_at)
            .all()
        )
        actions = [row.action for row in rows]
        assert actions == [
            "runbook.created",
            "runbook.updated",
            "runbook.deleted",
        ]
        assert all(row.tenant_id == "t1" for row in rows)
        assert all(row.actor == "alice" for row in rows)
        assert rows[0].detail["name"] == "payment.md"
        assert rows[1].detail["size_bytes"] == len(
            updated_content.encode("utf-8")
        )


def test_runbook_api_validation_limits_and_empty_cases(
    knowledge_client,
):
    headers = {"X-Tenant-Id": "t1"}
    assert (
        knowledge_client.put(
            "/v1/knowledge/runbooks/notes.txt",
            headers=headers,
            json={"content": "x"},
        ).status_code
        == 400
    )
    assert (
        knowledge_client.put(
            "/v1/knowledge/runbooks/.hidden.md",
            headers=headers,
            json={"content": "x"},
        ).status_code
        == 400
    )
    assert (
        knowledge_client.get(
            "/v1/knowledge/runbooks/bad.txt", headers=headers
        ).status_code
        == 400
    )
    assert (
        knowledge_client.put(
            "/v1/knowledge/runbooks/blank.md",
            headers=headers,
            json={"content": "   \n"},
        ).status_code
        == 400
    )
    too_large = knowledge_client.put(
        "/v1/knowledge/runbooks/big.md",
        headers=headers,
        json={"content": "x" * 201},
    )
    assert too_large.status_code == 413

    # 写入失败/非法路径不落盘
    store = knowledge_client.runbook_store
    with pytest.raises(ValueError):
        store.write_document("t1", "../escape.md", "x")
    with pytest.raises(ValueError):
        store.write_document("t1/../t2", "ok.md", "x")
    with pytest.raises(ValueError):
        store.read_document("t1", "../escape.md")
    with pytest.raises(RunbookTooLargeError):
        store.write_document("t1", "big.md", "x" * 10, max_bytes=5)
    root = Path(knowledge_client.settings.runbook_dir)
    assert not (root / "escape.md").exists()
    assert not (root.parent / "escape.md").exists()

    # 符号链接目标必须拒绝（若平台允许创建符号链接）
    tenant_dir = root / "t1"
    tenant_dir.mkdir(parents=True, exist_ok=True)
    outside = root.parent / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    link = tenant_dir / "link.md"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported on this platform")
    response = knowledge_client.get(
        "/v1/knowledge/runbooks/link.md", headers=headers
    )
    assert response.status_code == 400
    listing = knowledge_client.get(
        "/v1/knowledge/runbooks", headers=headers
    )
    assert listing.json()["runbooks"] == []
