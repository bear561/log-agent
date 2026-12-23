# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/sync.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录同步：YAML → services/repos 表（租户隔离、软停用）
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel
from sqlalchemy.orm import Session

from logagent.catalog.loader import load_catalog_dir
from logagent.config import get_settings
from logagent.storage.models import Repo, Service


class SyncReport(BaseModel):
    created: int = 0
    updated: int = 0
    deactivated: int = 0
    repos_upserted: int = 0


class CatalogSyncService:
    """按租户同步服务目录 YAML 到数据库；事务提交由调用方负责。"""

    def __init__(self, catalog_dir: str | Path | None = None) -> None:
        self._catalog_dir = Path(catalog_dir) if catalog_dir is not None else None

    def sync(self, db: Session, *, tenant_id: str) -> SyncReport:
        """全量同步租户目录：upsert 服务/仓库，YAML 中消失的服务软停用。"""
        catalog_dir = self._catalog_dir or Path(get_settings().catalog_dir)
        entries = load_catalog_dir(catalog_dir, tenant_id)

        report = SyncReport()
        existing_services = {
            row.name: row
            for row in db.query(Service).filter(Service.tenant_id == tenant_id).all()
        }
        loaded_names: set[str] = set()

        for entry in entries:
            loaded_names.add(entry.service)
            entry_json = entry.model_dump(mode="json")
            row = existing_services.get(entry.service)
            if row is None:
                db.add(
                    Service(
                        tenant_id=tenant_id,
                        name=entry.service,
                        entry=entry_json,
                        is_active=True,
                    )
                )
                report.created += 1
            else:
                row.entry = entry_json
                row.is_active = True
                report.updated += 1

        for name, row in existing_services.items():
            if name not in loaded_names and row.is_active:
                row.is_active = False
                report.deactivated += 1

        for entry in entries:
            for repo_entry in entry.repos:
                resolved = repo_entry.resolved_url()
                repo = (
                    db.query(Repo)
                    .filter(
                        Repo.tenant_id == tenant_id,
                        Repo.provider == repo_entry.provider,
                        Repo.name == repo_entry.project,
                    )
                    .first()
                )
                if repo is None:
                    db.add(
                        Repo(
                            tenant_id=tenant_id,
                            name=repo_entry.project,
                            provider=repo_entry.provider,
                            url=resolved,
                            credential_env=repo_entry.credential_env,
                            path_prefix=repo_entry.path_prefix,
                            default_language=repo_entry.language,
                        )
                    )
                else:
                    repo.url = resolved
                    repo.credential_env = repo_entry.credential_env
                    repo.path_prefix = repo_entry.path_prefix
                    repo.default_language = repo_entry.language
                report.repos_upserted += 1

        return report


__all__ = ["CatalogSyncService", "SyncReport"]
