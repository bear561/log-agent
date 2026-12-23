# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/feedback.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : 反馈写回 Case Memory：人工确认案例落库，错误反馈抑制历史案例命中
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from logagent.llm.redact import redact
from logagent.storage.models import Incident, KnowledgeCase

_ACTIVE_RATINGS = ("correct", "partial")
_VALID_RATINGS = ("correct", "partial", "wrong")


def _report_fields(incident: Incident) -> tuple[str, str, str]:
    """从事故报告抽取脱敏后的 (摘要, 根因, 处置动作) 文本。"""
    report: dict[str, Any] = (
        incident.report if isinstance(incident.report, dict) else {}
    )
    summary = redact(str(report.get("summary") or "")).strip()[:2000]
    root_parts: list[str] = []
    hypotheses = report.get("hypotheses")
    if isinstance(hypotheses, list):
        for item in hypotheses[:3]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            mechanism = str(item.get("mechanism") or "").strip()
            if title and mechanism:
                root_parts.append(f"{title}: {mechanism}")
            elif title or mechanism:
                root_parts.append(title or mechanism)
    root_cause = redact("\n".join(root_parts))[:4000]
    action_parts: list[str] = []
    actions = report.get("suggested_actions")
    if isinstance(actions, list):
        for action in actions[:5]:
            text = str(action).strip()
            if text:
                action_parts.append(text)
    resolution = redact("\n".join(action_parts))[:4000]
    return summary, root_cause, resolution


def apply_feedback_to_case_memory(
    session: Session,
    incident: Incident,
    *,
    rating: str,
    comment: str | None,
    actor: str,
) -> str:
    """把人工反馈写回案例记忆；返回 stored/updated/rejected。"""
    if rating not in _VALID_RATINGS:
        raise ValueError("invalid feedback rating")
    cleaned_comment = (
        redact(comment)[:2000] if comment else None
    )
    summary, root_cause, resolution = _report_fields(incident)
    status = "active" if rating in _ACTIVE_RATINGS else "rejected"
    existing = (
        session.query(KnowledgeCase)
        .filter(
            KnowledgeCase.tenant_id == incident.tenant_id,
            KnowledgeCase.incident_id == incident.id,
        )
        .first()
    )
    if existing is None:
        session.add(
            KnowledgeCase(
                tenant_id=incident.tenant_id,
                incident_id=incident.id,
                title=incident.title[:512],
                service=incident.service,
                summary=summary,
                root_cause=root_cause,
                resolution=resolution,
                feedback_rating=rating,
                feedback_comment=cleaned_comment,
                actor=str(actor)[:255],
                status=status,
            )
        )
        session.flush()
        return "stored" if status == "active" else "rejected"
    existing.title = incident.title[:512]
    existing.service = incident.service
    existing.summary = summary
    existing.root_cause = root_cause
    existing.resolution = resolution
    existing.feedback_rating = rating
    existing.feedback_comment = cleaned_comment
    existing.actor = str(actor)[:255]
    existing.status = status
    session.flush()
    return "updated" if status == "active" else "rejected"


__all__ = ["apply_feedback_to_case_memory"]
