# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_source_routing.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 日志源路由测试：服务目录 log_sources 解析与回退语义
"""

from __future__ import annotations

from contextlib import contextmanager

import yaml

from logagent.catalog.deploy_resolver import catalog_source_router
from logagent.catalog.sync import CatalogSyncService
from logagent.sources import FakeSource
from logagent.sources.registry import SourceRegistry


def _scope(session_factory):
    @contextmanager
    def scope():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    return scope


def test_registry_routes_only_declared_sources_when_catalog_declares():
    a, b = FakeSource(name="a"), FakeSource(name="b")
    registry = SourceRegistry([a, b], service_router=lambda t, s: ["b", "missing"])
    assert [s.name for s in registry.resolve("payment-api", tenant_id="t1")] == ["b"]
    assert len(registry.resolve(None, tenant_id="t1")) == 2
    assert len(registry.resolve("payment-api")) == 2  # 未传 tenant 保持现状

    empty_declared = SourceRegistry([a, b], service_router=lambda t, s: [])
    assert empty_declared.resolve("payment-api", tenant_id="t1") == []


def test_router_reads_active_catalog_and_falls_back_when_undeclared(
    session_factory, tmp_path
):
    (tmp_path / "t1").mkdir()
    (tmp_path / "t1" / "payment.yaml").write_text(
        yaml.safe_dump(
            {
                "service": "payment-api",
                "log_sources": ["loki_prod"],
                "repos": [],
                "deploys": {},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "t1" / "empty.yaml").write_text(
        yaml.safe_dump({"service": "order-api", "repos": [], "deploys": {}}),
        encoding="utf-8",
    )
    with session_factory() as session:
        CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()

    router = catalog_source_router(_scope(session_factory))
    assert router("t1", "payment-api") == ["loki_prod"]
    assert router("t1", "order-api") is None
    assert router("t1", "unknown") is None
    assert router("t2", "payment-api") is None

    registry = SourceRegistry(
        [FakeSource(name="loki_prod"), FakeSource(name="es_prod")],
        service_router=router,
    )
    assert [
        s.name for s in registry.resolve("payment-api", tenant_id="t1")
    ] == ["loki_prod"]
    assert len(registry.resolve("payment-api", tenant_id="t2")) == 2
    assert len(registry.resolve("order-api", tenant_id="t1")) == 2
