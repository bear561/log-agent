# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/hypotheses.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 假设生成节点：基于证据目录产出结构化根因假设草稿并校验引用
"""

from __future__ import annotations

import json
from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import (
    emit,
    parse_json_model,
    render_evidence_catalog,
)
from logagent.graph.state import AgentState
from logagent.llm.base import ChatMessage, LLMError
from logagent.models.agent import NodeError, ReportDraft
from logagent.models.incident import Confidence
from logagent.prompts import load_prompt


def ground_draft(
    draft: ReportDraft, known_ids: set[str]
) -> tuple[ReportDraft, bool]:
    """过滤悬空引用与无有效证据的假设；返回 (新草稿, 是否有悬空)。"""
    had_dangling = False
    grounded = []
    for hypothesis in draft.hypotheses:
        valid = [
            evidence_id
            for evidence_id in hypothesis.evidence_ids
            if evidence_id in known_ids
        ]
        if len(valid) != len(hypothesis.evidence_ids):
            had_dangling = True
        if not valid:
            had_dangling = True
            continue
        grounded.append(
            hypothesis.model_copy(update={"evidence_ids": valid})
        )
    if len(grounded) != len(draft.hypotheses):
        had_dangling = True
    return (
        draft.model_copy(update={"hypotheses": grounded}),
        had_dangling,
    )


def make_generate_hypotheses_node(deps: GraphDeps):
    """创建假设生成节点（闭包绑定运行时依赖）。"""
    async def generate_hypotheses_node(
        state: AgentState,
    ) -> dict[str, Any]:
        """调用强模型生成报告草稿；引用校验失败时先让模型修正一次，仍失败则降级。"""
        budget = state["budget"]
        if reason := budget.exhausted(deps.now()):
            budget.flag(reason)
            return {"draft": state.get("draft"), "budget": budget}
        evidence = state.get("evidence", [])
        known_ids = {item.id for item in evidence}
        plan = state.get("plan")
        alert = state.get("alert")
        context = {
            "question": state.get("question", ""),
            "alert": (
                alert.model_dump(mode="json", exclude={"raw"})
                if alert is not None
                else None
            ),
            "plan": plan.model_dump(mode="json") if plan else None,
            "degraded_flags": list(budget.degraded_flags),
            "verification_hints": state.get("verification_hints") or [],
        }
        messages = [
            ChatMessage(role="system", content=load_prompt("hypotheses")),
            ChatMessage(
                role="user",
                content=(
                    "排查上下文:\n"
                    + json.dumps(context, ensure_ascii=False)
                    + "\n\n证据目录:\n"
                    + render_evidence_catalog(evidence)
                ),
            ),
        ]
        emit(
            {
                "type": "progress",
                "node": "generate_hypotheses",
                "detail": "基于证据生成根因假设",
            }
        )
        draft: ReportDraft | None = None
        errors: list[NodeError] = []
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
                    NodeError(
                        node="generate_hypotheses",
                        message=str(exc),
                        transient=exc.transient,
                    )
                )
                budget.flag("llm_unavailable")
                break
            budget.record_usage(response.usage)
            try:
                candidate = parse_json_model(ReportDraft, response.text)
            except (ValueError, TypeError) as exc:
                if attempt == 0:
                    messages.append(
                        ChatMessage(
                            role="assistant", content=response.text
                        )
                    )
                    messages.append(
                        ChatMessage(
                            role="user",
                            content=(
                                f"输出无法解析为报告草稿 JSON（{exc}）。"
                                "请只输出符合要求的 JSON。"
                            ),
                        )
                    )
                    continue
                errors.append(
                    NodeError(
                        node="generate_hypotheses",
                        message=f"报告草稿解析失败: {exc}",
                    )
                )
                budget.flag("hypotheses_degraded")
                break
            grounded, had_dangling = ground_draft(candidate, known_ids)
            if had_dangling and attempt == 0:
                messages.append(
                    ChatMessage(role="assistant", content=response.text)
                )
                messages.append(
                    ChatMessage(
                        role="user",
                        content=(
                            "部分假设引用了不存在或缺失的证据 ID。"
                            f"可用 ID: {sorted(known_ids)}。"
                            "请只使用目录中的证据 ID 修正后重新输出 JSON。"
                        ),
                    )
                )
                continue
            if had_dangling:
                grounded = grounded.model_copy(
                    update={"confidence": Confidence.LOW}
                )
                budget.flag("citation_degraded")
            draft = grounded
            break
        if draft is None:
            budget.flag("hypotheses_degraded")
        emit(
            {
                "type": "progress",
                "node": "generate_hypotheses",
                "detail": (
                    f"生成 {len(draft.hypotheses) if draft else 0} 条假设"
                ),
            }
        )
        return {"draft": draft, "budget": budget, "errors": errors}

    return generate_hypotheses_node


__all__ = ["ground_draft", "make_generate_hypotheses_node"]
