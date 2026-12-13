# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_health.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 健康检查与日志源列表 API 测试
"""

from fastapi.testclient import TestClient

from logagent.api.app import app

client = TestClient(app)


def test_healthz() -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_metrics_endpoint() -> None:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "logagent_http_requests_total" in response.text


def test_readyz_ok(monkeypatch) -> None:
    from logagent.api.routes import health

    monkeypatch.setattr(health, "check_database", lambda: True)
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_readyz_database_unavailable(monkeypatch) -> None:
    from logagent.api.routes import health

    monkeypatch.setattr(health, "check_database", lambda: False)
    response = client.get("/readyz")
    assert response.status_code == 503


def test_list_sources_includes_fake() -> None:
    response = client.get("/v1/sources")
    assert response.status_code == 200
    payload = response.json()
    names = {source["name"] for source in payload["sources"]}
    assert "fake" in names
