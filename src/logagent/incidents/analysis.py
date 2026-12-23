# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/analysis.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 告警事故分析辅助：构造告警状态、保存报告/证据并推进事故状态
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from logagent.graph.budget import BudgetState
from logagent.graph.state import AgentState
from logagent.incidents.lifecycle import transition_incident
from logagent.models.alert import IncidentStatus
from logagent.models.incident import AlertPayload, IncidentReport
from logagent.observability.audit import record_audit
from logagent.storage.models import Incident, IncidentEvidence
from logagent.utils.time import ensure_utc, utcnow


def alert_from_incident(incident: Incident) -> AlertPayload:
    """由已落库事故还原告警负载，供分析图作为输入使用。"""
    return AlertPayload(
        source=incident.source or "incident",
        name=incident.alert_name or incident.title,
        status="firing",
        severity=incident.severity or "warning",
        service=incident.service,
        labels=dict(incident.labels or {}),
        annotations=dict(incident.annotations or {}),
        starts_at=ensure_utc(incident.window_start),
        raw=dict(incident.raw_alert or {}),
    )


def build_alert_state(
    incident: Incident, *, budget: BudgetState
) -> AgentState:
    """构造 alert 模式分析的初始图状态，thread_id 固定为 incident:<id>。"""
    starts = ensure_utc(incident.window_start)
    return {
        "run_id": f"incident:{incident.id}",
        "tenant_id": incident.tenant_id,
        "mode": "alert",
        "incident_id": incident.id,
        "question": incident.title,
        "service": incident.service,
        "since": starts.isoformat(),
        "until": None,
        "alert": alert_from_incident(incident),
        "plan": None,
        "pending_evidence": [],
        "evidence": [],
        "draft": None,
        "critiques": [],
        "verification_rounds": 0,
        "verification_hints": [],
        "needs_more_evidence": False,
        "review": None,
        "answer": None,
        "report": None,
        "budget": budget,
        "errors": [],
    }


def save_incident_report(
    db: Session,
    incident: Incident,
    report: IncidentReport,
    *,
    transition_to_analyzed: bool,
    actor: str = "worker",
) -> None:
    """重建事故证据行并写入报告；按需要推进 analyzing → analyzed 与审计。"""
    db.query(IncidentEvidence).filter(
        IncidentEvidence.tenant_id == incident.tenant_id,
        IncidentEvidence.incident_id == incident.id,
    ).delete(synchronize_session=False)
    for item in report.evidence:
        db.add(
            IncidentEvidence(
                tenant_id=incident.tenant_id,
                incident_id=incident.id,
                kind=item.kind.value,
                source=item.source[:128],
                locator=item.locator[:512],
                excerpt=item.excerpt,
                query=item.query,
                score=item.score,
            )
        )
    incident.report = report.model_dump(mode="json")
    detail = {
        "confidence": report.confidence.value,
        "hypotheses": len(report.hypotheses),
        "evidence_count": len(report.evidence),
        "needs_human": report.needs_human,
        "missing_evidence": list(report.missing_evidence),
        "prompt_version": report.prompt_version,
        "review_decision": report.review_decision,
    }
    if not transition_to_analyzed:
        record_audit(
            db,
            tenant_id=incident.tenant_id,
            actor=actor,
            action="incident.pending_review",
            resource_type="incident",
            resource_id=incident.id,
            detail=detail,
        )
        return
    current = IncidentStatus(incident.status)
    if current is IncidentStatus.CLOSED:
        record_audit(
            db,
            tenant_id=incident.tenant_id,
            actor=actor,
            action="incident.analysis_report_saved",
            resource_type="incident",
            resource_id=incident.id,
            detail=detail,
        )
        return
    if current is not IncidentStatus.ANALYZING:
        previous = transition_incident(
            incident, IncidentStatus.ANALYZING, now=utcnow()
        )
        record_audit(
            db,
            tenant_id=incident.tenant_id,
            actor=actor,
            action="incident.analyzing_started",
            resource_type="incident",
            resource_id=incident.id,
            detail={"from": previous.value, "to": "analyzing"},
        )
    transition_incident(incident, IncidentStatus.ANALYZED, now=utcnow())
    record_audit(
        db,
        tenant_id=incident.tenant_id,
        actor=actor,
        action="incident.analyzed",
        resource_type="incident",
        resource_id=incident.id,
        detail=detail,
    )


__all__ = [
    "alert_from_incident",
    "build_alert_state",
    "save_incident_report",
]
