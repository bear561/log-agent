# -*- coding: utf-8 -*-
"""
@File    : src/logagent/observability/audit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 审计日志写入：谁在何时对什么资源做了什么
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from logagent.storage.models import AuditLog


def record_audit(
    db: Session,
    *,
    tenant_id: str,
    actor: str,
    action: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
    ip: str | None = None,
) -> AuditLog:
    """追加一条审计记录；事务提交由调用方负责。"""
    entry = AuditLog(
        tenant_id=tenant_id,
        actor=actor,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
        ip=ip,
    )
    db.add(entry)
    return entry


__all__ = ["record_audit"]