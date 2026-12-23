# -*- coding: utf-8 -*-
"""
@File    : src/logagent/models/incident.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 事故领域模型：告警、证据、假设与调查报告
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from logagent.utils.time import ensure_utc


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    WARNING = "warning"
    INFO = "info"


class AlertPayload(BaseModel):
    """来自任意告警平台的归一化告警。"""

    source: str
    name: str
    status: Literal["firing", "resolved"] = "firing"
    severity: str = "warning"
    service: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime
    event_key: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator("starts_at")
    @classmethod
    def _validate_start(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class EvidenceKind(StrEnum):
    LOG = "log"
    CODE = "code"
    CHANGE = "change"
    KNOWLEDGE = "knowledge"
    METRIC = "metric"


class Evidence(BaseModel):
    """可引用的证据片段。报告中的每条论断都必须引用一条。"""

    id: str
    kind: EvidenceKind
    source: str
    locator: str
    excerpt: str
    query: str | None = None
    score: float | None = None


class HypothesisCategory(StrEnum):
    CODE_DEFECT = "code_defect"
    DEPLOY_REGRESSION = "deploy_regression"
    CONFIG_DEPENDENCY = "config_dependency"
    CAPACITY = "capacity"
    DATA_ANOMALY = "data_anomaly"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Hypothesis(BaseModel):
    id: str
    title: str
    mechanism: str
    category: HypothesisCategory = HypothesisCategory.UNKNOWN
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: Confidence = Confidence.LOW
    verification: list[str] = Field(default_factory=list)


class CritiqueVerdict(StrEnum):
    SUPPORTED = "supported"
    WEAK = "weak"
    REFUTED = "refuted"


class Critique(BaseModel):
    hypothesis_id: str
    verdict: CritiqueVerdict
    issues: list[str] = Field(default_factory=list)
    needs_more_evidence: bool = False
    suggested_query: str | None = None


class IncidentReport(BaseModel):
    summary: str
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    impact: str = ""
    suggested_actions: list[str] = Field(default_factory=list)
    confidence: Confidence = Confidence.LOW
    needs_human: bool = True
    evidence: list[Evidence] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    prompt_version: str | None = None
    model: str | None = None
    review_decision: str | None = None
    review_comment: str | None = None

    def dangling_evidence_ids(self) -> list[str]:
        """返回假设中引用但不在报告证据列表里的悬空证据 ID。"""
        known = {item.id for item in self.evidence}
        return [
            evidence_id
            for hypothesis in self.hypotheses
            for evidence_id in hypothesis.evidence_ids
            if evidence_id not in known
        ]
