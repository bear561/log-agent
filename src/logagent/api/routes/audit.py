# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/audit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 审计查询 API：按动作、资源与时间过滤
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog
from logagent.utils.time import parse_time

router = APIRouter(
    prefix="/v1/audit",
    tags=["audit"],
    dependencies=[Depends(require_api_token)],
)


def _serialize(entry: AuditLog) -> dict[str, Any]:
    """序列化审计日志行。"""
    return {
        "id": entry.id,
        "actor": entry.actor,
        "action": entry.action,
        "resource_type": entry.resource_type,
        "resource_id": entry.resource_id,
        "detail": entry.detail,
        "ip": entry.ip,
        "created_at": entry.created_at,
    }


@router.get("")
def list_audit(
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """按动作、资源类型/ID 与时间区间过滤审计日志，时间倒序返回。"""
    query = db.query(AuditLog).filter(AuditLog.tenant_id == tenant)
    if action:
        query = query.filter(AuditLog.action == action)
    if resource_type:
        query = query.filter(AuditLog.resource_type == resource_type)
    if resource_id:
        query = query.filter(AuditLog.resource_id == resource_id)
    try:
        if since:
            query = query.filter(AuditLog.created_at >= parse_time(since))
        if until:
            query = query.filter(AuditLog.created_at <= parse_time(until))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rows = query.order_by(AuditLog.created_at.desc()).limit(limit).all()
    return {"entries": [_serialize(row) for row in rows]}


__all__ = ["router"]