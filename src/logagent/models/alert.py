# -*- coding: utf-8 -*-
"""
@File    : src/logagent/models/alert.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警闭环领域模型：入库决策与批量结果
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class AlertDecision(StrEnum):
    """单条告警的入库决策。"""

    CREATED = "created"
    DEDUPED = "deduped"
    SUPPRESSED = "suppressed"
    REPLAY = "replay"


class IncidentStatus(StrEnum):
    """事故生命周期状态。"""

    OPEN = "open"
    ANALYZING = "analyzing"
    ANALYZED = "analyzed"
    ACKNOWLEDGED = "acknowledged"
    CLOSED = "closed"


class IngestOutcome(BaseModel):
    """一条告警入库后的可见结果。"""

    incident_id: str
    fingerprint: str
    decision: AlertDecision
    status: str
    occurrence_count: int
    storm: bool = False


class IngestBatchResult(BaseModel):
    """一次 Webhook 的批量入库结果。delivery_ids 仅供内部入队使用。"""

    received: int
    results: list[IngestOutcome]
    delivery_ids: list[str] = Field(default_factory=list, exclude=True)


__all__ = [
    "AlertDecision",
    "IncidentStatus",
    "IngestBatchResult",
    "IngestOutcome",
]