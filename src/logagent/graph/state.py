# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/state.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : LangGraph 图状态 AgentState 定义
"""

from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from logagent.graph.budget import BudgetState
from logagent.models.agent import ChatAnswer, InvestigationPlan, NodeError
from logagent.models.incident import AlertPayload, Evidence, IncidentReport


class AgentState(TypedDict, total=False):
    """图共享状态。证据与错误在各节点间累加。"""

    run_id: str
    tenant_id: str
    mode: Literal["chat", "alert"]
    question: str
    service: str | None
    since: str | None
    until: str | None
    alert: AlertPayload | None
    plan: InvestigationPlan | None
    evidence: Annotated[list[Evidence], operator.add]
    answer: ChatAnswer | None
    report: IncidentReport | None
    budget: BudgetState
    errors: Annotated[list[NodeError], operator.add]


__all__ = ["AgentState"]
