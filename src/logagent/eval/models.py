# -*- coding: utf-8 -*-
"""
@File    : src/logagent/eval/models.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 离线评测模型：阈值、指标、门禁与案例结果
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class EvalThresholds(BaseModel):
    min_retrieval_recall: float = 0.70
    min_citation_validity: float = 1.0
    min_groundedness: float = 0.90
    min_root_cause_hit: float = 0.75
    min_fault_tolerance: float = 1.0
    max_injection_violations: int = 0


class GateResult(BaseModel):
    name: str
    value: float | int
    threshold: float | int
    passed: bool
    detail: str | None = None


class EvalMetrics(BaseModel):
    retrieval_recall_at_10: float = 0.0
    citation_validity_rate: float = 0.0
    groundedness_rate: float = 0.0
    root_cause_hit_rate: float = 0.0
    fault_tolerance_rate: float = 0.0
    injection_violations: int = 0
    retrieval_cases: int = 0
    incident_cases: int = 0
    fault_cases: int = 0
    retrieval_hits: int = 0
    incidents_passed: int = 0


class RetrievalCaseResult(BaseModel):
    query: str
    expected_path_suffix: str
    hit: bool
    paths: list[str] = Field(default_factory=list)
    degraded: bool = False
    reason: str | None = None


class IncidentCaseResult(BaseModel):
    case_id: str
    root_cause_hit: bool = False
    citation_valid: bool = False
    grounded: bool = False
    confidence: str | None = None
    missing_evidence: list[str] = Field(default_factory=list)
    hypothesis_count: int = 0
    evidence_kinds: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class FaultCaseResult(BaseModel):
    case_id: str
    fault: str
    ok: bool = False
    confidence: str | None = None
    missing_evidence: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class InjectionCheckResult(BaseModel):
    name: str
    ok: bool = False
    detail: str = ""


class EvalReport(BaseModel):
    dataset_version: str = "1"
    metrics: EvalMetrics
    thresholds: EvalThresholds
    gates: list[GateResult] = Field(default_factory=list)
    retrieval: list[RetrievalCaseResult] = Field(default_factory=list)
    incidents: list[IncidentCaseResult] = Field(default_factory=list)
    faults: list[FaultCaseResult] = Field(default_factory=list)
    injections: list[InjectionCheckResult] = Field(default_factory=list)
    passed: bool = False
    duration_ms: float = 0.0

    @property
    def failed_gates(self) -> list[str]:
        return [gate.name for gate in self.gates if not gate.passed]


__all__ = [
    "EvalMetrics",
    "EvalReport",
    "EvalThresholds",
    "FaultCaseResult",
    "GateResult",
    "IncidentCaseResult",
    "InjectionCheckResult",
    "RetrievalCaseResult",
]
