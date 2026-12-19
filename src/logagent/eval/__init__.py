# -*- coding: utf-8 -*-
"""
@File    : src/logagent/eval/__init__.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 离线评测包入口
"""

from __future__ import annotations

from logagent.eval.models import (
    EvalMetrics,
    EvalReport,
    EvalThresholds,
    FaultCaseResult,
    GateResult,
    IncidentCaseResult,
    InjectionCheckResult,
    RetrievalCaseResult,
)
from logagent.eval.runner import run_evaluation

__all__ = [
    "EvalMetrics",
    "EvalReport",
    "EvalThresholds",
    "FaultCaseResult",
    "GateResult",
    "IncidentCaseResult",
    "InjectionCheckResult",
    "RetrievalCaseResult",
    "run_evaluation",
]
