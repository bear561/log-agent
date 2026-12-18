# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_catalog.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录测试：加载校验、同步软停用、部署解析与更新
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from logagent.catalog.deploy_resolver import (
    ServiceNotFound,
    get_service_entry,
    resolve_deploy,
    set_deploy,
)
from logagent.catalog.loader import CatalogLoadError, load_catalog_dir
from logagent.catalog.sync import CatalogSyncService
from logagent.storage.models import Repo, Service


def _write(dirpath: Path, name: str, data: dict) -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / name).write_text(yaml.safe_dump(data), encoding="utf-8")


def _service(**over) -> dict:
    base = {
        "service": "payment-api",
        "team": "pay",
        "repos": [
            {"provider": "gitlab", "project": "pay/payment-api", "language": "java"}
        ],
        "log_sources": ["loki_prod"],
        "deploys": {
            "prod": {
                "commit": "abc1234",
                "deployed_at": "2026-12-15T10:00:00Z",
                "by": "ci",
            }
        },
        "owners": ["@payment-team"],
    }
    base.update(over)
    return base


def test_loader_validates_and_reports_all_errors(tmp_path):
    tenant_dir = tmp_path / "t1"
    _write(tenant_dir, "ok.yaml", _service())
    entries = load_catalog_dir(tmp_path, "t1")
    assert len(entries) == 1
    assert (
        entries[0].repos[0].resolved_url()
        == "https://gitlab.com/pay/payment-api.git"
    )
    assert entries[0].deploys["prod"].deployed_at is not None
    assert entries[0].deploys["prod"].deployed_at.tzinfo is not None
    assert load_catalog_dir(tmp_path, "missing-tenant") == []

    bad = tmp_path / "t2"
    _write(
        bad,
        "bad.yaml",
        _service(service="Bad Name", deploys={"prod": {"commit": "xyz"}}),
    )
    _write(
        bad,
        "generic.yaml",
        _service(
            service="g",
            repos=[{"provider": "generic", "project": "x"}],
        ),
    )
    with pytest.raises(CatalogLoadError) as exc:
        load_catalog_dir(tmp_path, "t2")
    text = "\n".join(exc.value.errors)
    assert "bad.yaml" in text
    assert "generic.yaml" in text and "url" in text.lower()


def test_loader_rejects_duplicate_service_names_across_files(tmp_path):
    _write(tmp_path / "t1", "a.yaml", _service())
    _write(tmp_path / "t1", "b.yaml", _service(team="other"))
    with pytest.raises(CatalogLoadError) as exc:
        load_catalog_dir(tmp_path, "t1")
    assert any("重复" in err and "payment-api" in err for err in exc.value.errors)


def test_sync_upserts_repos_and_deactivates_missing_services(
    session_factory, tmp_path
):
    _write(tmp_path / "t1", "payment.yaml", _service())
    _write(tmp_path / "t2", "payment.yaml", _service(service="other", team="x"))
    with session_factory() as session:
        report = CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()
        assert report.created == 1 and report.repos_upserted == 1
        repo = session.query(Repo).filter_by(tenant_id="t1").one()
        assert repo.name == "pay/payment-api" and repo.provider == "gitlab"
        assert session.query(Service).filter_by(tenant_id="t2").count() == 0

        _write(tmp_path / "t1", "payment.yaml", _service(owners=["@new-team"]))
        report = CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()
        assert report.updated == 1 and report.deactivated == 0
        assert session.query(Repo).filter_by(tenant_id="t1").count() == 1

        (tmp_path / "t1" / "payment.yaml").unlink()
        report = CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()
        assert report.deactivated == 1
        row = (
            session.query(Service)
            .filter_by(tenant_id="t1", name="payment-api")
            .one()
        )
        assert row.is_active is False
        assert session.query(Repo).count() == 1


def test_sync_invalid_yaml_writes_nothing(session_factory, tmp_path):
    _write(tmp_path / "t1", "payment.yaml", _service())
    with session_factory() as session:
        CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()
    _write(
        tmp_path / "t1",
        "broken.yaml",
        {"service": "x", "repos": [{"provider": "generic", "project": "p"}]},
    )
    with session_factory() as session:
        with pytest.raises(CatalogLoadError):
            CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        assert session.query(Service).filter_by(tenant_id="t1", name="x").count() == 0


def test_deploy_resolver_and_set_deploy(session_factory, tmp_path):
    _write(tmp_path / "t1", "payment.yaml", _service())
    with session_factory() as session:
        CatalogSyncService(tmp_path).sync(session, tenant_id="t1")
        session.commit()
        deploy = resolve_deploy(session, tenant_id="t1", service="payment-api")
        assert deploy is not None
        assert deploy.commit == "abc1234" and deploy.env == "prod"
        assert deploy.deployed_at == datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
        assert (
            resolve_deploy(
                session, tenant_id="t1", service="payment-api", env="staging"
            )
            is None
        )
        assert (
            resolve_deploy(session, tenant_id="t2", service="payment-api") is None
        )

        updated = set_deploy(
            session,
            tenant_id="t1",
            service="payment-api",
            env="prod",
            commit="def5678",
            by="alice",
        )
        session.commit()
        assert updated.commit == "def5678"
        entry = get_service_entry(
            session, tenant_id="t1", service="payment-api"
        )
        assert entry is not None
        assert entry.deploys["prod"].commit == "def5678"
        assert entry.deploys["prod"].by == "alice"
        assert resolve_deploy(session, tenant_id="t1", service="payment-api").commit == (
            "def5678"
        )

        with pytest.raises(ServiceNotFound):
            set_deploy(
                session,
                tenant_id="t2",
                service="payment-api",
                env="prod",
                commit="def5678",
            )
        with pytest.raises(ValueError):
            set_deploy(
                session,
                tenant_id="t1",
                service="payment-api",
                env="prod",
                commit="not-a-sha",
            )
        with pytest.raises(ValueError):
            set_deploy(
                session,
                tenant_id="t1",
                service="payment-api",
                env="Prod Env",
                commit="def5678",
            )
