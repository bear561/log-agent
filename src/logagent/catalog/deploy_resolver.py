# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/deploy_resolver.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 部署解析与写入：按服务/环境取部署 commit，并生成日志源路由回调
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy.orm import Session

from logagent.catalog.models import (
    ENV_NAME_PATTERN,
    DeployEntry,
    ServiceEntry,
)
from logagent.models.code import DeployRef
from logagent.storage.models import Service
from logagent.utils.time import utcnow

SessionScopeFactory = Callable[[], AbstractContextManager[Session]]
ServiceSourceRouter = Callable[[str, str], list[str] | None]


class ServiceNotFound(LookupError):
    """服务目录中不存在该租户的 active 服务。"""


def get_service_entry(
    db: Session, *, tenant_id: str, service: str
) -> ServiceEntry | None:
    """读取租户 active 服务的目录条目；不存在或数据损坏返回 None。"""
    row = (
        db.query(Service)
        .filter(
            Service.tenant_id == tenant_id,
            Service.name == service,
            Service.is_active.is_(True),
        )
        .first()
    )
    if row is None:
        return None
    try:
        return ServiceEntry.model_validate(row.entry)
    except ValidationError:
        return None


def resolve_deploy(
    db: Session, *, tenant_id: str, service: str, env: str = "prod"
) -> DeployRef | None:
    """解析服务在指定环境的部署 commit；无条目/环境/commit 时返回 None。"""
    entry = get_service_entry(db, tenant_id=tenant_id, service=service)
    if entry is None:
        return None
    deploy = entry.deploys.get(env)
    if deploy is None or not deploy.commit:
        return None
    return DeployRef(
        service=service,
        env=env,
        commit=deploy.commit.lower(),
        deployed_at=deploy.deployed_at,
        by=deploy.by,
    )


def set_deploy(
    db: Session,
    *,
    tenant_id: str,
    service: str,
    env: str,
    commit: str,
    deployed_at: datetime | None = None,
    by: str | None = None,
) -> DeployRef:
    """更新服务某环境的部署 commit（仅修改 JSON 字段并打时间戳，不提交事务）。"""
    row = (
        db.query(Service)
        .filter(
            Service.tenant_id == tenant_id,
            Service.name == service,
            Service.is_active.is_(True),
        )
        .first()
    )
    if row is None:
        raise ServiceNotFound(f"服务不存在: {service}")
    if not ENV_NAME_PATTERN.match(env):
        raise ValueError(f"非法部署环境名 '{env}'")

    deploy = DeployEntry(commit=commit, deployed_at=deployed_at, by=by)
    entry = ServiceEntry.model_validate(row.entry)
    payload = entry.model_dump(mode="json")
    payload.setdefault("deploys", {})[env] = deploy.model_dump(mode="json")
    row.entry = payload
    row.updated_at = utcnow()
    return DeployRef(
        service=service,
        env=env,
        commit=deploy.commit.lower(),
        deployed_at=deploy.deployed_at,
        by=deploy.by,
    )


def catalog_source_router(
    session_scope_factory: SessionScopeFactory,
) -> ServiceSourceRouter:
    """构造日志源路由回调：服务声明了 log_sources 时只返回声明源，否则 None。"""

    def route(tenant_id: str, service: str) -> list[str] | None:
        """返回服务声明的 log_sources；未声明时返回 None 表示不限制。"""
        with session_scope_factory() as session:
            entry = get_service_entry(
                session, tenant_id=tenant_id, service=service
            )
        if entry is None or not entry.log_sources:
            return None
        return list(entry.log_sources)

    return route


__all__ = [
    "ServiceNotFound",
    "ServiceSourceRouter",
    "catalog_source_router",
    "get_service_entry",
    "resolve_deploy",
    "set_deploy",
]
