# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/synthesize.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 综合节点：基于证据撰写结论并校验引用
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit, parse_json_model, render_evidence_catalog
from logagent.graph.state import AgentState
from logagent.llm.base import ChatMessage, LLMError
from logagent.models.agent import ChatAnswer, NodeError
from logagent.models.incident import Confidence
from logagent.prompts import load_prompt


def make_synthesize_node(deps: GraphDeps):
    """创建综合节点（闭包绑定运行时依赖）。"""
    async def synthesize_node(state: AgentState) -> dict[str, Any]:
        """按证据目录生成聊天结论；引用悬空时先重试，最终仍悬空则过滤并降级。"""
        budget = state["budget"]
        evidence = state.get("evidence", [])
        known_ids = {item.id for item in evidence}
        question = state.get("question", "")
        emit({"type": "progress", "node": "synthesize", "detail": "综合证据生成结论"})

        messages = [
            ChatMessage(role="system", content=load_prompt("synthesize")),
            ChatMessage(
                role="user",
                content=(
                    f"用户问题: {question}\n\n证据目录:\n"
                    f"{render_evidence_catalog(evidence)}"
                ),
            ),
        ]

        answer: ChatAnswer | None = None
        errors: list[NodeError] = []
        last_text = ""
        for attempt in range(2):
            if reason := budget.exhausted(deps.now()):
                budget.flag(reason)
                break
            try:
                response = await deps.router.complete(
                    "strong", messages, max_tokens=8192, json_mode=True
                )
            except LLMError as exc:
                errors.append(
                    NodeError(node="synthesize", message=str(exc), transient=exc.transient)
                )
                budget.flag("llm_unavailable")
                break
            budget.record_usage(response.usage)
            last_text = response.text
            try:
                candidate = parse_json_model(ChatAnswer, response.text)
            except (ValueError, TypeError) as exc:
                if attempt == 0:
                    messages.append(ChatMessage(role="assistant", content=response.text))
                    messages.append(
                        ChatMessage(
                            role="user",
                            content=f"输出无法解析（{exc}）。请只输出符合要求的 JSON。",
                        )
                    )
                    continue
                errors.append(NodeError(node="synthesize", message=f"结论解析失败: {exc}"))
                budget.flag("synthesis_degraded")
                break

            # 校验引用：第一次发现悬空 ID 时让模型修正，第二次则过滤并降级置信度
            dangling = candidate.dangling_evidence_ids(known_ids)
            if dangling and attempt == 0:
                messages.append(ChatMessage(role="assistant", content=response.text))
                messages.append(
                    ChatMessage(
                        role="user",
                        content=(
                            f"引用了不存在的证据 ID: {dangling}。"
                            f"可用 ID: {sorted(known_ids)}。请修正后重新输出 JSON。"
                        ),
                    )
                )
                continue
            if dangling:
                candidate = candidate.model_copy(
                    update={
                        "evidence_ids": [
                            item for item in candidate.evidence_ids if item in known_ids
                        ],
                        "confidence": Confidence.LOW,
                    }
                )
                budget.flag("citation_degraded")
            answer = candidate
            break

        if answer is None:
            if last_text.strip():
                answer = ChatAnswer(
                    answer=last_text.strip(),
                    evidence_ids=[],
                    confidence=Confidence.LOW,
                    missing_evidence=["structured_citations"],
                )
                budget.flag("synthesis_degraded")
            # 否则由 finalize 生成规则化的降级结论

        if answer is not None and not any(item.kind.value == "log" for item in evidence):
            answer = answer.model_copy(update={"confidence": Confidence.LOW})
            if "log" not in answer.missing_evidence:
                answer.missing_evidence.append("log")

        return {"answer": answer, "budget": budget, "errors": errors}

    return synthesize_node


__all__ = ["make_synthesize_node"]
