# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/admin.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : 管理端 API：日志源配置 CRUD/测试、服务目录编辑同步、仓库索引状态
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.catalog.admin import (
    CatalogAdminError,
    delete_service_yaml,
    restore_service_yaml,
    validate_service_name,
    validate_tenant_id,
    write_service_yaml,
)
from logagent.catalog.loader import CatalogLoadError
from logagent.catalog.models import ServiceEntry
from logagent.catalog.sync import CatalogSyncService
from logagent.config import get_settings
from logagent.observability.audit import record_audit
from logagent.sources import build_registry
from logagent.sources.configs import (
    SourceConfigError,
    aclose_source,
    build_source,
    sanitize_source_config,
    validate_source_config,
    validate_source_name,
)
from logagent.storage.db import get_db
from logagent.storage.models import (
    LogSourceConfig,
    Repo,
    RepoCommit,
    Service,
)
from logagent.utils.time import ensure_utc

router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_api_token)],
)


class SourceUpsertRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["file", "loki", "clickhouse", "elasticsearch"]
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class SourceTestRequest(BaseModel):
    id: str | None = None
    name: str = Field(default="test", max_length=64)
    kind: Literal["file", "loki", "clickhouse", "elasticsearch"]
    config: dict[str, Any] = Field(default_factory=dict)


async def actor_name(x_actor: str | None = Header(default=None)) -> str:
    """从 X-Actor 请求头读取操作人，缺省记为 api。"""
    return x_actor or "api"


def _client_ip(request: Request) -> str | None:
    """取客户端 IP 供审计记录使用。"""
    return request.client.host if request.client else None


def _checked_tenant(tenant: str) -> str:
    """校验租户 ID 合法性，非法时转为 400。"""
    try:
        return validate_tenant_id(tenant)
    except CatalogAdminError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_source(row: LogSourceConfig) -> dict[str, Any]:
    """序列化日志源配置，并对敏感字段做脱敏。"""
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "enabled": bool(row.enabled),
        "config": sanitize_source_config(
            row.kind, dict(row.config or {})
        ),
        "created_at": ensure_utc(row.created_at)
        if row.created_at is not None
        else None,
        "updated_at": ensure_utc(row.updated_at)
        if row.updated_at is not None
        else None,
    }


async def _registered_sources(
    rows: list[LogSourceConfig],
) -> list[dict[str, Any]]:
    """试构建环境变量 + 数据库配置合并后的源列表，标注每个源来源并关闭连接。"""
    settings = get_settings()
    env_registry = build_registry(settings, source_configs=[])
    env_names = {source.name for source in env_registry.all()}
    registry = build_registry(settings, source_configs=rows)
    try:
        return [
            {
                "name": source.name,
                "origin": "env" if source.name in env_names else "config",
                "capabilities": source.capabilities().model_dump(),
            }
            for source in registry.all()
        ]
    finally:
        for source in registry.all():
            await aclose_source(source)
        for source in env_registry.all():
            await aclose_source(source)


def _get_source_row(
    db: Session, tenant: str, source_id: str
) -> LogSourceConfig:
    """按租户读取日志源配置，不存在时返回 404。"""
    row = (
        db.query(LogSourceConfig)
        .filter(
            LogSourceConfig.tenant_id == tenant,
            LogSourceConfig.id == source_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="source not found")
    return row


async def _validated_config(
    name: str,
    kind: str,
    raw: dict[str, Any],
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """校验并规范化日志源配置，再试构建一次以确认可用。"""
    try:
        normalized = validate_source_config(kind, raw, existing=existing)
    except (SourceConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        source = build_source(name, kind, normalized)
    except (SourceConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await aclose_source(source)
    return normalized


@router.get("/sources")
async def list_admin_sources(
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """列出当前租户的日志源配置，并附带合并环境中已注册的源能力。"""
    checked = _checked_tenant(tenant)
    rows = (
        db.query(LogSourceConfig)
        .filter(LogSourceConfig.tenant_id == checked)
        .order_by(LogSourceConfig.name)
        .all()
    )
    return {
        "tenant": checked,
        "sources": [_serialize_source(row) for row in rows],
        "registered": await _registered_sources(rows),
    }


@router.post("/sources", status_code=201)
async def create_admin_source(
    payload: SourceUpsertRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """新建租户级日志源配置：校验名称、查重、规范化配置并记审计。"""
    checked = _checked_tenant(tenant)
    try:
        validate_source_name(payload.name)
    except SourceConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duplicate = (
        db.query(LogSourceConfig)
        .filter(
            LogSourceConfig.tenant_id == checked,
            LogSourceConfig.name == payload.name,
        )
        .first()
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="source name already exists")
    normalized = await _validated_config(
        payload.name, payload.kind, payload.config
    )
    row = LogSourceConfig(
        tenant_id=checked,
        name=payload.name,
        kind=payload.kind,
        enabled=payload.enabled,
        config=normalized,
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        tenant_id=checked,
        actor=actor,
        action="source.created",
        resource_type="log_source",
        resource_id=row.id,
        detail={
            "name": row.name,
            "kind": row.kind,
            "enabled": bool(row.enabled),
        },
        ip=_client_ip(request),
    )
    db.commit()
    return _serialize_source(row)


@router.put("/sources/{source_id}")
async def update_admin_source(
    source_id: str,
    payload: SourceUpsertRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """更新日志源配置；同类型保留旧值供敏感字段留空时回填，并检查重名。"""
    checked = _checked_tenant(tenant)
    row = _get_source_row(db, checked, source_id)
    try:
        validate_source_name(payload.name)
    except SourceConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duplicate = (
        db.query(LogSourceConfig)
        .filter(
            LogSourceConfig.tenant_id == checked,
            LogSourceConfig.name == payload.name,
            LogSourceConfig.id != row.id,
        )
        .first()
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="source name already exists")
    existing_config = (
        dict(row.config or {}) if row.kind == payload.kind else None
    )
    normalized = await _validated_config(
        payload.name,
        payload.kind,
        payload.config,
        existing=existing_config,
    )
    row.name = payload.name
    row.kind = payload.kind
    row.enabled = payload.enabled
    row.config = normalized
    record_audit(
        db,
        tenant_id=checked,
        actor=actor,
        action="source.updated",
        resource_type="log_source",
        resource_id=row.id,
        detail={
            "name": row.name,
            "kind": row.kind,
            "enabled": bool(row.enabled),
        },
        ip=_client_ip(request),
    )
    db.commit()
    return _serialize_source(row)


@router.delete("/sources/{source_id}")
def delete_admin_source(
    source_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """删除日志源配置并记录审计。"""
    checked = _checked_tenant(tenant)
    row = _get_source_row(db, checked, source_id)
    name = row.name
    db.delete(row)
    record_audit(
        db,
        tenant_id=checked,
        actor=actor,
        action="source.deleted",
        resource_type="log_source",
        resource_id=source_id,
        detail={"name": name},
        ip=_client_ip(request),
    )
    db.commit()
    return {"deleted": True, "id": source_id, "name": name}


@router.post("/sources/test")
async def test_admin_source(
    payload: SourceTestRequest,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """用提交的配置做一次连通性健康检查；提供 id 时可复用已存配置的回填。"""
    checked = _checked_tenant(tenant)
    existing: dict[str, Any] | None = None
    if payload.id:
        row = _get_source_row(db, checked, payload.id)
        if row.kind == payload.kind:
            existing = dict(row.config or {})
    try:
        normalized = validate_source_config(
            payload.kind, payload.config, existing=existing
        )
    except (SourceConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    test_name = payload.name.strip() or f"test-{payload.kind}"
    source = None
    try:
        source = build_source(test_name, payload.kind, normalized)
        healthy = bool(await source.health())
        message = "ok" if healthy else "unhealthy"
    except (SourceConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        healthy = False
        message = f"health check failed: {type(exc).__name__}"
    finally:
        if source is not None:
            await aclose_source(source)
    return {
        "id": payload.id,
        "name": test_name,
        "kind": payload.kind,
        "healthy": healthy,
        "message": message,
    }


@router.get("/services")
def list_admin_services(
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """列出当前租户启用中的服务目录条目。"""
    checked = _checked_tenant(tenant)
    rows = (
        db.query(Service)
        .filter(
            Service.tenant_id == checked,
            Service.is_active.is_(True),
        )
        .order_by(Service.name)
        .all()
    )
    services: list[dict[str, Any]] = []
    for row in rows:
        try:
            entry = ServiceEntry.model_validate(row.entry)
        except ValidationError:
            continue
        services.append(entry.model_dump(mode="json"))
    return {"tenant": checked, "services": services}


@router.put("/services/{name}")
def save_admin_service(
    name: str,
    payload: ServiceEntry,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """写入服务 YAML 并同步目录；同步失败时回滚文件与数据库。"""
    checked = _checked_tenant(tenant)
    try:
        validate_service_name(name)
    except CatalogAdminError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.service != name:
        raise HTTPException(
            status_code=400, detail="service name mismatch"
        )
    settings = get_settings()
    catalog_dir = settings.catalog_dir
    try:
        path, previous = write_service_yaml(
            catalog_dir, checked, payload
        )
    except CatalogAdminError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        report = CatalogSyncService(catalog_dir).sync(
            db, tenant_id=checked
        )
    except CatalogLoadError as exc:
        restore_service_yaml(path, previous)
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail={
                "message": "catalog validation failed",
                "errors": exc.errors,
            },
        ) from exc
    except Exception:
        restore_service_yaml(path, previous)
        db.rollback()
        raise HTTPException(
            status_code=500, detail="catalog sync failed"
        ) from None
    record_audit(
        db,
        tenant_id=checked,
        actor=actor,
        action="catalog.service_saved",
        resource_type="service",
        resource_id=name,
        detail={
            "service": name,
            "created": previous is None,
            "report": report.model_dump(),
        },
        ip=_client_ip(request),
    )
    db.commit()
    return {
        "service": payload.model_dump(mode="json"),
        "created": previous is None,
        "report": report.model_dump(),
    }


@router.delete("/services/{name}")
def delete_admin_service(
    name: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """删除服务 YAML 并同步目录；文件不存在返回 404，同步失败时恢复文件。"""
    checked = _checked_tenant(tenant)
    try:
        validate_service_name(name)
    except CatalogAdminError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    settings = get_settings()
    catalog_dir = settings.catalog_dir
    try:
        path, previous = delete_service_yaml(
            catalog_dir, checked, name
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="service not found"
        ) from exc
    except CatalogAdminError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        report = CatalogSyncService(catalog_dir).sync(
            db, tenant_id=checked
        )
    except CatalogLoadError as exc:
        restore_service_yaml(path, previous)
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail={
                "message": "catalog validation failed",
                "errors": exc.errors,
            },
        ) from exc
    except Exception:
        restore_service_yaml(path, previous)
        db.rollback()
        raise HTTPException(
            status_code=500, detail="catalog sync failed"
        ) from None
    record_audit(
        db,
        tenant_id=checked,
        actor=actor,
        action="catalog.service_deleted",
        resource_type="service",
        resource_id=name,
        detail={"service": name, "report": report.model_dump()},
        ip=_client_ip(request),
    )
    db.commit()
    return {
        "deleted": True,
        "service": name,
        "report": report.model_dump(),
    }


def _serialize_commit(row: RepoCommit) -> dict[str, Any]:
    """序列化仓库某次 commit 的索引统计与时间。"""
    return {
        "commit": row.commit,
        "status": row.status,
        "error": row.error,
        "symbol_count": row.symbol_count,
        "chunk_count": row.chunk_count,
        "embedded_count": row.embedded_count,
        "truncated_files": row.truncated_files,
        "indexed_at": ensure_utc(row.indexed_at)
        if row.indexed_at is not None
        else None,
        "updated_at": ensure_utc(row.updated_at)
        if row.updated_at is not None
        else None,
    }


@router.get("/repos")
def list_admin_repos(
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """列出仓库及其最近 10 条索引记录，按更新时间和 commit 倒序。"""
    checked = _checked_tenant(tenant)
    repos = (
        db.query(Repo)
        .filter(Repo.tenant_id == checked)
        .order_by(Repo.name)
        .all()
    )
    repo_ids = [row.id for row in repos]
    commits_by_repo: dict[str, list[RepoCommit]] = {}
    if repo_ids:
        commit_rows = (
            db.query(RepoCommit)
            .filter(
                RepoCommit.tenant_id == checked,
                RepoCommit.repo_id.in_(repo_ids),
            )
            .all()
        )
        for commit_row in commit_rows:
            commits_by_repo.setdefault(commit_row.repo_id, []).append(
                commit_row
            )
    payload: list[dict[str, Any]] = []
    for repo in repos:
        commits = commits_by_repo.get(repo.id, [])
        commits.sort(
            key=lambda item: (
                ensure_utc(item.updated_at).timestamp()
                if item.updated_at is not None
                else 0.0,
                item.commit,
            ),
            reverse=True,
        )
        payload.append(
            {
                "id": repo.id,
                "name": repo.name,
                "provider": repo.provider,
                "url": repo.url,
                "credential_env": repo.credential_env,
                "path_prefix": repo.path_prefix,
                "default_language": repo.default_language,
                "commits": [
                    _serialize_commit(item) for item in commits[:10]
                ],
            }
        )
    return {"tenant": checked, "repos": payload}


__all__ = ["router"]
