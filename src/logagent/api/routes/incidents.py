# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/incidents.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 事故 API：列表、详情、确认、关闭与重开
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.api.queue import enqueue_job
from logagent.config import get_settings
from logagent.incidents.lifecycle import InvalidTransition, transition_incident
from logagent.knowledge.feedback import apply_feedback_to_case_memory
from logagent.llm.redact import redact
from logagent.models.alert import IncidentStatus
from logagent.notifications.service import (
    NotificationService,
    notification_job_id,
)
from logagent.observability.audit import record_audit
from logagent.observability.metrics import (
    FEEDBACK_RATINGS,
    INCIDENT_REANALYSIS,
    INCIDENT_REOPENS,
    INCIDENT_RESOLUTIONS,
)
from logagent.storage.db import get_db
from logagent.storage.models import (
    Incident,
    IncidentEvidence,
    IncidentFeedback,
)
from logagent.utils.time import ensure_utc, parse_time, utcnow

logger = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/v1/incidents",
    tags=["incidents"],
    dependencies=[Depends(require_api_token)],
)


async def actor_name(x_actor: str | None = Header(default=None)) -> str:
    return x_actor or "api"


def _get_incident(
    db: Session, incident_id: str, tenant: str
) -> Incident:
    incident = (
        db.query(Incident)
        .filter(Incident.id == incident_id, Incident.tenant_id == tenant)
        .first()
    )
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return incident


def _serialize(incident: Incident) -> dict[str, Any]:
    return {
        "id": incident.id,
        "tenant_id": incident.tenant_id,
        "fingerprint": incident.fingerprint,
        "service": incident.service,
        "title": incident.title,
        "status": incident.status,
        "severity": incident.severity,
        "window_start": incident.window_start,
        "window_end": incident.window_end,
        "occurrence_count": incident.occurrence_count,
        "storm_count": incident.storm_count,
        "alert_name": incident.alert_name,
        "source": incident.source,
        "labels": incident.labels,
        "annotations": incident.annotations,
        "last_seen_at": incident.last_seen_at,
        "acknowledged_at": incident.acknowledged_at,
        "closed_at": incident.closed_at,
        "created_at": incident.created_at,
        "updated_at": incident.updated_at,
    }


def _evidence(
    db: Session, incident_id: str, tenant: str
) -> list[dict[str, Any]]:
    rows = (
        db.query(IncidentEvidence)
        .filter(
            IncidentEvidence.incident_id == incident_id,
            IncidentEvidence.tenant_id == tenant,
        )
        .all()
    )
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "source": row.source,
            "locator": row.locator,
            "excerpt": row.excerpt,
            "score": row.score,
        }
        for row in rows
    ]


@router.get("")
def list_incidents(
    status: str | None = None,
    service: str | None = None,
    since: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = db.query(Incident).filter(Incident.tenant_id == tenant)
    if status:
        query = query.filter(Incident.status == status)
    if service:
        query = query.filter(Incident.service == service)
    if since:
        try:
            query = query.filter(Incident.last_seen_at >= parse_time(since))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    rows = (
        query.order_by(Incident.last_seen_at.desc()).limit(limit).all()
    )
    return {"incidents": [_serialize(row) for row in rows]}


@router.get("/{incident_id}")
def get_incident(
    incident_id: str,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    data = _serialize(incident)
    data["report"] = incident.report
    data["evidence"] = _evidence(db, incident.id, tenant)
    return data


async def _apply_transition(
    db: Session,
    *,
    incident_id: str,
    target: IncidentStatus,
    tenant: str,
    actor: str,
    ip: str | None,
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    now = utcnow()
    try:
        previous = transition_incident(incident, target, now=now)
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if target is IncidentStatus.CLOSED and previous is not IncidentStatus.CLOSED:
        INCIDENT_RESOLUTIONS.observe(
            max(
                0.0,
                (now - ensure_utc(incident.created_at)).total_seconds(),
            )
        )
    if target is IncidentStatus.OPEN and previous is IncidentStatus.CLOSED:
        INCIDENT_REOPENS.inc()

    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="incident.status_changed",
        resource_type="incident",
        resource_id=incident.id,
        detail={"from": previous.value, "to": target.value},
        ip=ip,
    )
    delivery_ids = NotificationService(
        get_settings().notification_channels
    ).create_for_incident(
        db,
        incident,
        event=f"status_changed:{previous.value}->{target.value}",
        text=f"事故状态变更：{previous.value} → {target.value}",
    )
    db.commit()

    for delivery_id in delivery_ids:
        try:
            await enqueue_job(
                "deliver_notification",
                delivery_id,
                job_id=notification_job_id(delivery_id, 0),
            )
        except Exception:
            logger.warning(
                "notification.enqueue_failed", delivery_id=delivery_id
            )

    return _serialize(incident)


@router.post("/{incident_id}/ack")
async def acknowledge_incident(
    incident_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await _apply_transition(
        db,
        incident_id=incident_id,
        target=IncidentStatus.ACKNOWLEDGED,
        tenant=tenant,
        actor=actor,
        ip=request.client.host if request.client else None,
    )


@router.post("/{incident_id}/close")
async def close_incident(
    incident_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await _apply_transition(
        db,
        incident_id=incident_id,
        target=IncidentStatus.CLOSED,
        tenant=tenant,
        actor=actor,
        ip=request.client.host if request.client else None,
    )


@router.post("/{incident_id}/reopen")
async def reopen_incident(
    incident_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await _apply_transition(
        db,
        incident_id=incident_id,
        target=IncidentStatus.OPEN,
        tenant=tenant,
        actor=actor,
        ip=request.client.host if request.client else None,
    )


class ReviewRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str | None = Field(default=None, max_length=2000)


@router.post("/{incident_id}/analyze", status_code=202)
async def analyze_incident_endpoint(
    incident_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    status = IncidentStatus(incident.status)
    if status is IncidentStatus.CLOSED:
        raise HTTPException(status_code=409, detail="incident is closed")
    if status is IncidentStatus.ANALYZING:
        raise HTTPException(
            status_code=409, detail="analysis already in progress"
        )
    try:
        transition_incident(incident, IncidentStatus.ANALYZING, now=utcnow())
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="incident.analyze_requested",
        resource_type="incident",
        resource_id=incident.id,
        detail={"from": status.value, "to": "analyzing"},
        ip=request.client.host if request.client else None,
    )
    db.commit()
    queued = True
    try:
        await enqueue_job(
            "analyze_incident",
            tenant,
            incident.id,
            job_id=f"analyze:{incident.id}:{uuid4().hex[:8]}",
        )
    except Exception:
        queued = False
        logger.warning(
            "incident.analysis_enqueue_failed", incident_id=incident.id
        )
    if queued:
        INCIDENT_REANALYSIS.labels("manual").inc()
    return {
        "incident_id": incident.id,
        "status": incident.status,
        "queued": queued,
    }


@router.post("/{incident_id}/review", status_code=202)
async def review_incident_endpoint(
    incident_id: str,
    body: ReviewRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    if IncidentStatus(incident.status) is not IncidentStatus.ANALYZING:
        raise HTTPException(
            status_code=409, detail="incident is not awaiting review"
        )
    report = incident.report
    if not isinstance(report, dict) or not report.get("needs_human"):
        raise HTTPException(
            status_code=409, detail="no pending human review"
        )
    comment = redact(body.comment)[:2000] if body.comment else None
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="incident.review_submitted",
        resource_type="incident",
        resource_id=incident.id,
        detail={"decision": body.decision, "comment": comment},
        ip=request.client.host if request.client else None,
    )
    db.commit()
    queued = True
    try:
        await enqueue_job(
            "resume_incident_review",
            tenant,
            incident.id,
            body.decision,
            comment or "",
            job_id=f"review:{incident.id}:{uuid4().hex[:8]}",
        )
    except Exception:
        queued = False
        logger.warning(
            "incident.review_enqueue_failed", incident_id=incident.id
        )
    return {
        "incident_id": incident.id,
        "decision": body.decision,
        "queued": queued,
    }


class FeedbackRequest(BaseModel):
    rating: Literal["correct", "partial", "wrong"]
    comment: str | None = Field(default=None, max_length=2000)


def _serialize_feedback(row: IncidentFeedback) -> dict[str, Any]:
    return {
        "id": row.id,
        "incident_id": row.incident_id,
        "rating": row.rating,
        "comment": row.comment,
        "actor": row.actor,
        "created_at": row.created_at,
    }


@router.post("/{incident_id}/feedback", status_code=201)
async def submit_incident_feedback(
    incident_id: str,
    body: FeedbackRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    if not incident.report:
        raise HTTPException(
            status_code=409, detail="incident has no report yet"
        )
    comment = redact(body.comment)[:2000] if body.comment else None
    row = IncidentFeedback(
        tenant_id=tenant,
        incident_id=incident.id,
        rating=body.rating,
        comment=comment,
        actor=actor,
    )
    db.add(row)
    db.flush()
    case_memory_action = apply_feedback_to_case_memory(
        db,
        incident,
        rating=body.rating,
        comment=comment,
        actor=actor,
    )
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="incident.feedback_submitted",
        resource_type="incident",
        resource_id=incident.id,
        detail={
            "feedback_id": row.id,
            "rating": body.rating,
            "comment": comment,
            "case_memory": case_memory_action,
        },
        ip=request.client.host if request.client else None,
    )
    db.commit()
    FEEDBACK_RATINGS.labels(body.rating).inc()
    payload = _serialize_feedback(row)
    payload["case_memory"] = case_memory_action
    return payload


@router.get("/{incident_id}/feedback")
def list_incident_feedback(
    incident_id: str,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = _get_incident(db, incident_id, tenant)
    rows = (
        db.query(IncidentFeedback)
        .filter(
            IncidentFeedback.tenant_id == tenant,
            IncidentFeedback.incident_id == incident.id,
        )
        .order_by(IncidentFeedback.created_at.desc(), IncidentFeedback.id)
        .all()
    )
    return {"feedback": [_serialize_feedback(row) for row in rows]}


__all__ = ["router"]