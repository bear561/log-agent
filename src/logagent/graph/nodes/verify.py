# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/verify.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : Critic 验证节点：逐条核查假设、调整置信度并给出补充取证建议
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
from logagent.llm.redact import redact
from logagent.models.agent import CriticOutput, NodeError, ReportDraft
from logagent.models.incident import Confidence, Critique, CritiqueVerdict
from logagent.prompts import load_prompt

_CONFIDENCE_ORDER = [Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]


def _downgrade(confidence: Confidence) -> Confidence:
    """把置信度下调一档，最低到 LOW。"""
    index = _CONFIDENCE_ORDER.index(confidence)
    return _CONFIDENCE_ORDER[max(0, index - 1)]


def apply_critiques(
    draft: ReportDraft, critiques: list[Critique]
) -> ReportDraft:
    """按 Critic 结论调整假设置信度并追加 verification 说明。"""
    by_hypothesis: dict[str, list[Critique]] = {}
    for critique in critiques:
        by_hypothesis.setdefault(critique.hypothesis_id, []).append(critique)
    updated = []
    for hypothesis in draft.hypotheses:
        confidence = hypothesis.confidence
        verification = list(hypothesis.verification)
        for critique in by_hypothesis.get(hypothesis.id, []):
            issues = [
                redact(str(issue)).strip()[:300]
                for issue in critique.issues[:5]
                if str(issue).strip()
            ]
            detail = f"critic:{critique.verdict.value}"
            if issues:
                detail += ": " + "; ".join(issues)
            verification.append(detail[:500])
            if critique.verdict is CritiqueVerdict.REFUTED:
                confidence = Confidence.LOW
            elif critique.verdict is CritiqueVerdict.WEAK:
                confidence = _downgrade(confidence)
        updated.append(
            hypothesis.model_copy(
                update={
                    "confidence": confidence,
                    "verification": verification[-10:],
                }
            )
        )
    return draft.model_copy(update={"hypotheses": updated})


def make_verify_hypotheses_node(deps: GraphDeps):
    """创建 Critic 验证节点（闭包绑定运行时依赖）。"""
    async def verify_hypotheses_node(
        state: AgentState,
    ) -> dict[str, Any]:
        """让 Critic 审查当前假设草稿，回写置信度与下一轮补证提示。"""
        budget = state["budget"]
        rounds = int(state.get("verification_rounds", 0)) + 1
        draft = state.get("draft")
        if draft is None:
            return {
                "draft": None,
                "critiques": [],
                "verification_hints": [],
                "needs_more_evidence": False,
                "verification_rounds": rounds,
                "budget": budget,
            }
        if reason := budget.exhausted(deps.now()):
            budget.flag(reason)
            return {
                "draft": draft,
                "critiques": [],
                "verification_hints": [],
                "needs_more_evidence": False,
                "verification_rounds": rounds,
                "budget": budget,
            }
        evidence = state.get("evidence", [])
        alert = state.get("alert")
        context = {
            "verification_round": rounds,
            "degraded_flags": list(budget.degraded_flags),
            "alert": (
                alert.model_dump(mode="json", exclude={"raw"})
                if alert is not None
                else None
            ),
            "verification_hints": state.get("verification_hints") or [],
        }
        hypotheses_json = json.dumps(
            [item.model_dump(mode="json") for item in draft.hypotheses],
            ensure_ascii=False,
        )
        messages = [
            ChatMessage(role="system", content=load_prompt("critic")),
            ChatMessage(
                role="user",
                content=(
                    "排查上下文:\n"
                    + json.dumps(context, ensure_ascii=False)
                    + "\n\n证据目录:\n"
                    + render_evidence_catalog(evidence)
                    + "\n\n待审查假设:\n"
                    + hypotheses_json
                ),
            ),
        ]
        emit(
            {
                "type": "progress",
                "node": "verify_hypotheses",
                "detail": "Critic 逐条核验假设",
            }
        )
        output: CriticOutput | None = None
        errors: list[NodeError] = []
        for attempt in range(2):
            if reason := budget.exhausted(deps.now()):
                budget.flag(reason)
                break
            try:
                response = await deps.router.complete(
                    "strong", messages, max_tokens=4096, json_mode=True
                )
            except LLMError as exc:
                errors.append(
                    NodeError(
                        node="verify_hypotheses",
                        message=str(exc),
                        transient=exc.transient,
                    )
                )
                budget.flag("llm_unavailable")
                break
            budget.record_usage(response.usage)
            try:
                output = parse_json_model(CriticOutput, response.text)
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
                                f"输出无法解析为 Critic JSON（{exc}）。"
                                "请只输出符合要求的 JSON。"
                            ),
                        )
                    )
                    continue
                errors.append(
                    NodeError(
                        node="verify_hypotheses",
                        message=f"Critic 输出解析失败: {exc}",
                    )
                )
                budget.flag("critic_degraded")
                break
            break
        if output is None:
            if "critic_degraded" not in budget.degraded_flags:
                budget.flag("critic_degraded")
            return {
                "draft": draft,
                "critiques": [],
                "verification_hints": [],
                "needs_more_evidence": False,
                "verification_rounds": rounds,
                "budget": budget,
                "errors": errors,
            }
        known_hypotheses = {item.id for item in draft.hypotheses}
        critiques = [
            item
            for item in output.critiques
            if item.hypothesis_id in known_hypotheses
        ]
        updated_draft = apply_critiques(draft, critiques)
        needs_more = bool(
            output.needs_more_evidence
            or any(item.needs_more_evidence for item in critiques)
        )
        hints: list[str] = []
        suggestions: list[str] = [*output.focus]
        suggestions.extend(
            item.suggested_query
            for item in critiques
            if item.suggested_query
        )
        for raw in suggestions:
            cleaned = redact(str(raw)).strip()[:300]
            if not cleaned or cleaned in hints:
                continue
            hints.append(cleaned)
            if len(hints) >= 5:
                break
        emit(
            {
                "type": "progress",
                "node": "verify_hypotheses",
                "detail": f"已审查 {len(critiques)} 条假设",
            }
        )
        return {
            "draft": updated_draft,
            "critiques": critiques,
            "verification_hints": hints,
            "needs_more_evidence": needs_more,
            "verification_rounds": rounds,
            "budget": budget,
            "errors": errors,
        }

    return verify_hypotheses_node


__all__ = ["apply_critiques", "make_verify_hypotheses_node"]
