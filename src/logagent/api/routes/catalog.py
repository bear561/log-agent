# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/catalog.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录 API：列出服务、从 YAML 同步、更新部署 commit
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.catalog.deploy_resolver import (
    ServiceNotFound,
    get_service_entry,
    set_deploy,
)
from logagent.catalog.loader import CatalogLoadError
from logagent.catalog.models import ServiceEntry
from logagent.catalog.sync import CatalogSyncService
from logagent.config import get_settings
from logagent.observability.audit import record_audit
from logagent.storage.db import get_db
from logagent.storage.models import Service
from logagent.utils.time import ensure_utc

router = APIRouter(
    prefix="/v1/catalog",
    tags=["catalog"],
    dependencies=[Depends(require_api_token)],
)


class DeployUpdateRequest(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-fA-F]{7,40}$")
    deployed_at: datetime | None = None
    by: str | None = Field(default=None, max_length=128)

    @field_validator("deployed_at")
    @classmethod
    def _to_utc(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


async def actor_name(x_actor: str | None = Header(default=None)) -> str:
    """从 X-Actor 请求头读取操作人，缺省记为 api。"""
    return x_actor or "api"


def _client_ip(request: Request) -> str | None:
    """取客户端 IP 供审计记录使用。"""
    return request.client.host if request.client else None


def _serialize_service(row: Service) -> dict[str, Any]:
    """序列化服务条目；数据库中条目损坏时返回最小占位结构。"""
    try:
        entry = ServiceEntry.model_validate(row.entry)
        payload = entry.model_dump(mode="json")
    except ValidationError:
        payload = {
            "service": row.name,
            "repos": [],
            "log_sources": [],
            "deploys": {},
            "owners": [],
        }
    payload["is_active"] = row.is_active
    return payload


@router.get("/services")
def list_services(
    include_inactive: bool = Query(default=False),
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """列出服务目录条目，默认过滤已停用服务。"""
    query = db.query(Service).filter(Service.tenant_id == tenant)
    if not include_inactive:
        query = query.filter(Service.is_active.is_(True))
    rows = query.order_by(Service.name).all()
    return {"services": [_serialize_service(row) for row in rows]}


@router.post("/sync")
def sync_catalog(
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """从 YAML 目录同步服务与仓库到数据库，并记录审计。"""
    settings = get_settings()
    service = CatalogSyncService(settings.catalog_dir)
    try:
        report = service.sync(db, tenant_id=tenant)
    except CatalogLoadError as exc:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail={
                "message": "catalog validation failed",
                "errors": exc.errors,
            },
        ) from exc
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="catalog.synced",
        resource_type="catalog",
        resource_id=tenant,
        detail=report.model_dump(),
        ip=_client_ip(request),
    )
    db.commit()
    return {"tenant": tenant, **report.model_dump()}


@router.put("/services/{name}/deploys/{env}")
def update_deploy(
    name: str,
    env: str,
    payload: DeployUpdateRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """更新指定服务在某个环境的部署 commit，并记录前后变化审计。"""
    before = get_service_entry(db, tenant_id=tenant, service=name)
    if before is None:
        raise HTTPException(status_code=404, detail="service not found")
    old_commit = (
        before.deploys[env].commit if env in before.deploys else None
    )
    try:
        deploy = set_deploy(
            db,
            tenant_id=tenant,
            service=name,
            env=env,
            commit=payload.commit,
            deployed_at=payload.deployed_at,
            by=payload.by,
        )
    except ServiceNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="catalog.deploy_updated",
        resource_type="service",
        resource_id=name,
        detail={"env": env, "from": old_commit, "to": deploy.commit},
        ip=_client_ip(request),
    )
    db.commit()
    return {
        "service": name,
        "env": env,
        "deploy": {
            "commit": deploy.commit,
            "deployed_at": (
                deploy.deployed_at.isoformat()
                if deploy.deployed_at is not None
                else None
            ),
            "by": deploy.by,
        },
    }


__all__ = [
    "DeployUpdateRequest",
    "actor_name",
    "router",
]
