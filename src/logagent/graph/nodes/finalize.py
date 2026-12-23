# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/finalize.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 收尾节点：聊天回答或告警根因报告的确定性校验、封顶与事件输出
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.llm.redact import redact
from logagent.models.agent import ChatAnswer
from logagent.models.incident import (
    Confidence,
    EvidenceKind,
    IncidentReport,
)
from logagent.prompts import PROMPT_VERSION

_CONFIDENCE_ORDER = [Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]


def _cap(confidence: Confidence, maximum: Confidence) -> Confidence:
    """把置信度封顶到不超过给定上限。"""
    current = _CONFIDENCE_ORDER.index(confidence)
    ceiling = _CONFIDENCE_ORDER.index(maximum)
    return _CONFIDENCE_ORDER[min(current, ceiling)]


def _model_name(router: Any) -> str | None:
    """尽力读取 strong 档模型名写入报告；路由器不支持或被测试替身替代时返回 None。"""
    model_for = getattr(router, "model_for", None)
    if not callable(model_for):
        return None
    try:
        return model_for("strong") or None
    except Exception:
        return None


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


def build_incident_report(
    state: AgentState, *, model: str | None = None
) -> IncidentReport:
    """确定性生成告警根因报告：引用校验、缺失证据与置信度封顶。"""
    evidence = list(state.get("evidence", []) or [])
    budget = state.get("budget")
    flags = set(budget.degraded_flags) if budget is not None else set()
    known_ids = {item.id for item in evidence}
    missing: list[str] = []

    def add_missing(name: str) -> None:
        if name and name not in missing:
            missing.append(name)

    draft = state.get("draft")
    if draft is None:
        compact = "；".join(
            redact(item.excerpt)[:120] for item in evidence[:5]
        )
        summary = (
            "自动根因报告生成不可用（模型故障或预算受限），"
            "以下为已取证摘要："
            + (compact or "无可用证据。")
        )
        hypotheses: list[Any] = []
        impact = ""
        actions: list[str] = []
        confidence = Confidence.LOW
        add_missing("hypotheses")
    else:
        confidence = draft.confidence
        summary = redact(draft.summary)
        impact = redact(draft.impact)
        actions = [
            redact(str(action))[:500]
            for action in draft.suggested_actions[:8]
            if str(action).strip()
        ]
        for item in draft.missing_evidence:
            if isinstance(item, str) and item.strip():
                add_missing(item.strip()[:64])
        grounded = []
        for hypothesis in draft.hypotheses:
            valid_ids = [
                evidence_id
                for evidence_id in hypothesis.evidence_ids
                if evidence_id in known_ids
            ]
            if not valid_ids:
                continue
            grounded.append(
                hypothesis.model_copy(
                    update={
                        "title": redact(hypothesis.title)[:300],
                        "mechanism": redact(hypothesis.mechanism)[:2000],
                        "evidence_ids": valid_ids,
                        "verification": [
                            redact(str(item))[:500]
                            for item in hypothesis.verification
                        ],
                    }
                )
            )
        hypotheses = grounded
        if not hypotheses:
            confidence = Confidence.LOW
            add_missing("grounded_hypotheses")

    has_log = any(item.kind == EvidenceKind.LOG for item in evidence)
    has_code = any(item.kind == EvidenceKind.CODE for item in evidence)
    if not has_log:
        confidence = _cap(confidence, Confidence.LOW)
        add_missing("log")
    if not has_code:
        confidence = _cap(confidence, Confidence.MEDIUM)
        add_missing("code")
    if "version_mismatch" in flags:
        confidence = _cap(confidence, Confidence.MEDIUM)
        add_missing("code_version_mismatch")
    if "critic_degraded" in flags:
        confidence = _cap(confidence, Confidence.MEDIUM)
        add_missing("critic_verification")

    review = state.get("review")
    raw_decision = (
        review.get("decision") if isinstance(review, dict) else None
    )
    review_decision = (
        raw_decision if raw_decision in ("approved", "rejected") else None
    )
    raw_comment = (
        review.get("comment") if isinstance(review, dict) else None
    )
    review_comment = (
        redact(raw_comment)[:2000]
        if isinstance(raw_comment, str) and raw_comment
        else None
    )
    needs_human = review_decision != "approved" and (
        review_decision == "rejected"
        or confidence != Confidence.HIGH
        or bool(missing)
    )
    return IncidentReport(
        summary=summary,
        hypotheses=hypotheses,
        impact=impact,
        suggested_actions=actions,
        confidence=confidence,
        needs_human=needs_human,
        evidence=evidence,
        missing_evidence=missing,
        prompt_version=PROMPT_VERSION,
        model=model,
        review_decision=review_decision,
        review_comment=review_comment,
    )


def make_finalize_node(deps: GraphDeps):
    """创建收尾节点（闭包绑定运行时依赖）。"""
    async def finalize_node(state: AgentState) -> dict[str, Any]:
        """alert 模式输出确定性报告，chat 模式脱敏并校准置信度后输出答案。"""
        budget = state["budget"]
        if state.get("mode") == "alert":
            report = build_incident_report(
                state, model=_model_name(deps.router)
            )
            emit(
                {
                    "type": "report",
                    "report": report.model_dump(mode="json"),
                }
            )
            return {"report": report, "budget": budget}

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


__all__ = ["build_incident_report", "make_finalize_node"]
