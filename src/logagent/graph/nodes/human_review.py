# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/human_review.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 人工确认节点：按告警严重级别 interrupt 等待人工决定并在恢复后继续
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.llm.redact import redact
from logagent.models.incident import AlertPayload

_SEVERITY_RANK = {"info": 0, "warning": 1, "high": 2, "critical": 3}
_THRESHOLD_RANK: dict[str, int | None] = {
    "never": None,
    "warning": 1,
    "high": 2,
    "critical": 3,
}


def review_required(
    alert: AlertPayload | None, severity_threshold: str
) -> bool:
    """判断告警严重级别是否达到需要人工确认的阈值；never 表示从不拦截。"""
    threshold = _THRESHOLD_RANK.get(severity_threshold)
    if threshold is None:
        return False
    severity = (
        (alert.severity if alert is not None else "warning") or "warning"
    ).lower()
    rank = _SEVERITY_RANK.get(severity, _SEVERITY_RANK["warning"])
    return rank >= threshold


def make_human_review_node(deps: GraphDeps):
    """创建人工确认节点（闭包绑定运行时依赖）。"""
    async def human_review_node(state: AgentState) -> dict[str, Any]:
        """达到阈值时 interrupt 等待人工批准/驳回，恢复后把脱敏结论写入 review。"""
        budget = state["budget"]
        if state.get("mode") != "alert" or not review_required(
            state.get("alert"),
            deps.settings.human_review_severity,
        ):
            return {"review": None}
        alert = state.get("alert")
        draft = state.get("draft")
        payload: dict[str, Any] = {
            "type": "human_review",
            "incident_id": state.get("incident_id"),
            "title": redact(state.get("question", ""))[:300],
            "severity": alert.severity if alert is not None else "warning",
            "summary": (
                redact(draft.summary)[:1000] if draft is not None else ""
            ),
            "hypotheses": [
                {
                    "id": item.id,
                    "title": redact(item.title)[:200],
                    "confidence": item.confidence.value,
                    "evidence_ids": item.evidence_ids,
                }
                for item in (draft.hypotheses if draft is not None else [])
            ],
        }
        emit(
            {
                "type": "progress",
                "node": "human_review",
                "detail": "等待人工确认",
            }
        )
        resolved = interrupt(payload)
        decision = "approved"
        comment = ""
        if isinstance(resolved, dict):
            raw_decision = resolved.get("decision")
            if raw_decision in ("approved", "rejected"):
                decision = raw_decision
            raw_comment = resolved.get("comment")
            if isinstance(raw_comment, str):
                comment = redact(raw_comment)[:2000]
        elif resolved in ("approved", "rejected"):
            decision = resolved
        emit(
            {
                "type": "progress",
                "node": "human_review",
                "detail": f"人工确认完成: {decision}",
            }
        )
        return {
            "review": {"decision": decision, "comment": comment},
            "budget": budget,
        }

    return human_review_node


__all__ = ["make_human_review_node", "review_required"]
