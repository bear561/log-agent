# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/cases.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Case Memory：从已分析事故报告中检索相似历史案例（租户/服务隔离）
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.knowledge.models import CaseHit
from logagent.knowledge.scoring import score_texts
from logagent.llm.redact import redact
from logagent.repos.indexer.embedder import EmbeddingProvider
from logagent.storage.models import Incident


def _report_text(report: object) -> tuple[str, str]:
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
    del settings
    stripped = query.strip() if isinstance(query, str) else ""
    if not stripped:
        return []
    statement = session.query(Incident).filter(
        Incident.tenant_id == tenant_id,
        Incident.report.isnot(None),
    )
    if service:
        statement = statement.filter(Incident.service == service)
    rows = (
        statement.order_by(Incident.last_seen_at.desc()).limit(200).all()
    )
    candidates: list[tuple[Incident, str, str]] = []
    for row in rows:
        summary, text = _report_text(row.report)
        if not text.strip():
            continue
        candidates.append((row, summary, text))
    if not candidates:
        return []
    query_text = f"{stripped} {service}".strip() if service else stripped
    scores = score_texts(
        query_text,
        [text for _row, _summary, text in candidates],
        embedder,
    )
    scored = [
        (row, summary, text, score)
        for (row, summary, text), score in zip(
            candidates, scores, strict=True
        )
        if score > 0.0
    ]
    scored.sort(
        key=lambda item: (-item[3], item[0].id)
    )
    resolved_limit = max(1, min(int(limit), 10))
    return [
        CaseHit(
            incident_id=row.id,
            title=row.title,
            service=row.service,
            score=float(score),
            summary=redact(summary)[:500],
            excerpt=redact(_text)[:1500],
        )
        for row, summary, _text, score in scored[:resolved_limit]
    ]


__all__ = ["search_cases"]
