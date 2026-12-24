# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/state.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : LangGraph 图状态 AgentState 定义
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from logagent.graph.budget import BudgetState
from logagent.models.agent import (
    ChatAnswer,
    InvestigationPlan,
    NodeError,
    ReportDraft,
)
from logagent.models.incident import (
    AlertPayload,
    Critique,
    Evidence,
    IncidentReport,
)


class AgentState(TypedDict, total=False):
    """图共享状态。错误与并行取证暂存证据在各节点间累加。"""

    run_id: str
    tenant_id: str
    mode: Literal["chat", "alert"]
    incident_id: str | None
    question: str
    service: str | None
    services: list[str]
    since: str | None
    until: str | None
    alert: AlertPayload | None
    plan: InvestigationPlan | None
    pending_evidence: Annotated[list[Evidence], operator.add]
    evidence: list[Evidence]
    draft: ReportDraft | None
    critiques: list[Critique]
    verification_rounds: int
    verification_hints: list[str]
    needs_more_evidence: bool
    review: dict[str, Any] | None
    answer: ChatAnswer | None
    report: IncidentReport | None
    budget: BudgetState
    errors: Annotated[list[NodeError], operator.add]


__all__ = ["AgentState"]
