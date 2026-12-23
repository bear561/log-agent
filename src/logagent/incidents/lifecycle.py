# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/lifecycle.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 事故生命周期状态机：合法转换、时间戳维护与非法转换拒绝
"""

from __future__ import annotations

from datetime import datetime

from logagent.models.alert import IncidentStatus
from logagent.storage.models import Incident

ALLOWED_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IncidentStatus.OPEN: frozenset(
        {IncidentStatus.ANALYZING, IncidentStatus.ACKNOWLEDGED, IncidentStatus.CLOSED}
    ),
    IncidentStatus.ANALYZING: frozenset(
        {IncidentStatus.ANALYZED, IncidentStatus.CLOSED}
    ),
    IncidentStatus.ANALYZED: frozenset(
        {IncidentStatus.ACKNOWLEDGED, IncidentStatus.ANALYZING, IncidentStatus.CLOSED}
    ),
    IncidentStatus.ACKNOWLEDGED: frozenset(
        {IncidentStatus.ANALYZING, IncidentStatus.CLOSED}
    ),
    IncidentStatus.CLOSED: frozenset({IncidentStatus.OPEN}),
}


class InvalidTransition(ValueError):
    """不允许的事故状态转换。"""


def can_transition(current: IncidentStatus, target: IncidentStatus) -> bool:
    """判断当前状态是否允许转换到目标状态。"""
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def ensure_transition(current: IncidentStatus, target: IncidentStatus) -> None:
    """校验状态转换合法性，非法时抛出 InvalidTransition。"""
    if not can_transition(current, target):
        raise InvalidTransition(
            f"invalid transition: {current.value} -> {target.value}"
        )


def transition_incident(
    incident: Incident, target: IncidentStatus, *, now: datetime
) -> IncidentStatus:
    """执行状态转换并维护时间戳；返回转换前的状态。"""
    previous = IncidentStatus(incident.status)
    ensure_transition(previous, target)

    incident.status = target.value
    if target is IncidentStatus.ACKNOWLEDGED:
        incident.acknowledged_at = now
    elif target is IncidentStatus.CLOSED:
        incident.closed_at = now
    elif target is IncidentStatus.OPEN:
        # 仅 closed -> open 合法；重开视为新一轮生命周期。
        incident.acknowledged_at = None
        incident.closed_at = None
    return previous


__all__ = [
    "ALLOWED_TRANSITIONS",
    "InvalidTransition",
    "can_transition",
    "ensure_transition",
    "transition_incident",
]