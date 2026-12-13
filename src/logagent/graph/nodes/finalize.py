# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/finalize.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 收尾节点：生成最终回答，失败时提供降级回复
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.llm.redact import redact
from logagent.models.agent import ChatAnswer
from logagent.models.incident import Confidence


def _degraded_answer(state: AgentState) -> ChatAnswer:
    """LLM 路径不可用或预算受限时的规则化兜底。"""
    evidence = state.get("evidence", [])
    lines = [
        "自动结论生成不可用（模型故障或预算受限），以下为已取证的日志摘要：",
    ]
    for item in evidence[:10]:
        lines.append(f"[{item.id}] {item.excerpt[:200]}")
    if not evidence:
        lines.append("未收集到任何证据。")
    return ChatAnswer(
        answer="\n".join(lines),
        evidence_ids=[item.id for item in evidence[:10]],
        confidence=Confidence.LOW,
        missing_evidence=["llm_synthesis"],
    )


def make_finalize_node(deps: GraphDeps):
    async def finalize_node(state: AgentState) -> dict[str, Any]:
        budget = state["budget"]
        answer = state.get("answer")
        if answer is None:
            answer = _degraded_answer(state)
            budget.flag("report_degraded")

        # 输出前统一脱敏，避免 PII / 密钥落库或回传
        answer = answer.model_copy(update={"answer": redact(answer.answer)})

        evidence = state.get("evidence", [])
        if not any(item.kind.value == "log" for item in evidence):
            answer = answer.model_copy(update={"confidence": Confidence.LOW})

        emit(
            {
                "type": "answer",
                "answer": answer.model_dump(mode="json"),
                "evidence": [item.model_dump(mode="json") for item in evidence],
                "degraded_flags": budget.degraded_flags,
                "tokens_used": budget.tokens_used,
                "tool_calls_used": budget.tool_calls_used,
            }
        )
        return {"answer": answer, "budget": budget}

    return finalize_node


__all__ = ["make_finalize_node"]
