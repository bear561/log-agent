# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/cases.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Case Memory：合并人工确认案例与历史报告检索相似事故（租户/服务隔离）
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.knowledge.models import CaseHit
from logagent.knowledge.scoring import score_texts
from logagent.llm.redact import redact
from logagent.repos.indexer.embedder import EmbeddingProvider
from logagent.storage.models import Incident, KnowledgeCase


@dataclass
class _Candidate:
    incident_id: str
    title: str
    service: str | None
    summary: str
    text: str
    rating: str | None = None
    curated: bool = False


def _report_text(report: object) -> tuple[str, str]:
    """从事故报告中抽取 (summary, 供检索的拼接文本)。"""
    if not isinstance(report, dict):
        return "", ""
    summary = str(report.get("summary") or "")
    parts = [summary] if summary else []
    hypotheses = report.get("hypotheses")
    if isinstance(hypotheses, list):
        for item in hypotheses:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            mechanism = str(item.get("mechanism") or "").strip()
            if title:
                parts.append(title)
            if mechanism:
                parts.append(mechanism)
    return summary, "\n".join(parts)


def _curated_text(row: KnowledgeCase) -> str:
    """把人工案例的摘要/根因/处置/评论拼成检索文本。"""
    pieces = [
        row.summary,
        row.root_cause,
        row.resolution,
        row.feedback_comment or "",
    ]
    return "\n".join(piece for piece in pieces if piece.strip())


def search_cases(
    session: Session,
    settings: Settings,
    *,
    tenant_id: str,
    query: str,
    service: str | None = None,
    limit: int = 5,
    embedder: EmbeddingProvider | None = None,
) -> list[CaseHit]:
    """检索租户内相似历史事故：人工确认案例优先合并，避免与报告重复。"""
    del settings
    stripped = query.strip() if isinstance(query, str) else ""
    if not stripped:
        return []
    curated_rows = (
        session.query(KnowledgeCase)
        .filter(KnowledgeCase.tenant_id == tenant_id)
        .all()
    )
    curated_ids = {row.incident_id for row in curated_rows}
    candidates: list[_Candidate] = []
    for row in curated_rows:
        if row.status != "active":
            continue
        if service and row.service != service:
            continue
        text = _curated_text(row)
        if not text.strip():
            continue
        candidates.append(
            _Candidate(
                incident_id=row.incident_id,
                title=row.title,
                service=row.service,
                summary=redact(row.summary)[:500],
                text=redact(text)[:1500],
                rating=row.feedback_rating,
                curated=True,
            )
        )

    statement = session.query(Incident).filter(
        Incident.tenant_id == tenant_id,
        Incident.report.isnot(None),
    )
    if service:
        statement = statement.filter(Incident.service == service)
    if curated_ids:
        statement = statement.filter(
            Incident.id.notin_(curated_ids)
        )
    legacy_rows = (
        statement.order_by(Incident.last_seen_at.desc()).limit(200).all()
    )
    for incident in legacy_rows:
        summary, text = _report_text(incident.report)
        if not text.strip():
            continue
        candidates.append(
            _Candidate(
                incident_id=incident.id,
                title=incident.title,
                service=incident.service,
                summary=redact(summary)[:500],
                text=redact(text)[:1500],
            )
        )
    if not candidates:
        return []
    query_text = f"{stripped} {service}".strip() if service else stripped
    scores = score_texts(
        query_text,
        [candidate.text for candidate in candidates],
        embedder,
    )
    scored = [
        (candidate, score)
        for candidate, score in zip(candidates, scores, strict=True)
        if score > 0.0
    ]
    scored.sort(
        key=lambda item: (-item[1], item[0].incident_id)
    )
    resolved_limit = max(1, min(int(limit), 10))
    return [
        CaseHit(
            incident_id=candidate.incident_id,
            title=candidate.title,
            service=candidate.service,
            score=float(score),
            summary=candidate.summary,
            excerpt=candidate.text,
            rating=candidate.rating,
            curated=candidate.curated,
        )
        for candidate, score in scored[:resolved_limit]
    ]


__all__ = ["search_cases"]
