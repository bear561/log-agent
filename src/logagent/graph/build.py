# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/build.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 构建 LangGraph 调查图：并行日志/代码取证、合并、假设与 Critic 验证、人工确认与收尾
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes import (
    make_code_analyst_node,
    make_finalize_node,
    make_generate_hypotheses_node,
    make_human_review_node,
    make_knowledge_analyst_node,
    make_log_analyst_node,
    make_merge_evidence_node,
    make_plan_node,
    make_synthesize_node,
    make_verify_hypotheses_node,
)
from logagent.graph.state import AgentState
from logagent.llm.base import LLMError

# 拓扑：
#
#   START -> plan
#     ├─(并行)─> log_analyst ─┐
#     │          code_analyst ┴─> merge_evidence
#     │                              ├─chat──> synthesize ──> finalize -> END
#     │                              └─alert─> generate_hypotheses
#     │                                          └─> verify_hypotheses
#     │                                                ├─回边(≤critic_max_rounds)
#     │                                                └─> human_review ─┐
#     └─(预算耗尽)──────────────────────────────────────────────────────> finalize
# 各分析员为并行分支；未配置代码情报时 code_analyst 立即返回、不调用 LLM。


def _retry_transient(exc: Exception) -> bool:
    return isinstance(exc, LLMError) and exc.transient


# 仅对可重试的瞬时 LLM 错误做指数退避重试
_RETRY = RetryPolicy(
    initial_interval=1.0,
    backoff_factor=2.0,
    max_attempts=3,
    retry_on=_retry_transient,
)


def build_graph(deps: GraphDeps, checkpointer=None):
    graph = StateGraph(AgentState)
    graph.add_node("plan", make_plan_node(deps), retry_policy=_RETRY)
    graph.add_node(
        "log_analyst", make_log_analyst_node(deps), retry_policy=_RETRY
    )
    graph.add_node(
        "code_analyst", make_code_analyst_node(deps), retry_policy=_RETRY
    )
    graph.add_node(
        "knowledge_analyst",
        make_knowledge_analyst_node(deps),
        retry_policy=_RETRY,
    )
    graph.add_node("merge_evidence", make_merge_evidence_node(deps))
    graph.add_node("synthesize", make_synthesize_node(deps), retry_policy=_RETRY)
    graph.add_node(
        "generate_hypotheses",
        make_generate_hypotheses_node(deps),
        retry_policy=_RETRY,
    )
    graph.add_node(
        "verify_hypotheses",
        make_verify_hypotheses_node(deps),
        retry_policy=_RETRY,
    )
    graph.add_node("human_review", make_human_review_node(deps))
    graph.add_node("finalize", make_finalize_node(deps))

    graph.add_edge(START, "plan")

    def after_plan(state: AgentState) -> str | list[str]:
        if state["budget"].exhausted(deps.now()):
            return "finalize"
        return ["log_analyst", "code_analyst", "knowledge_analyst"]

    def after_merge(state: AgentState) -> str:
        if state["budget"].exhausted(deps.now()):
            return "finalize"
        if state.get("mode", "chat") == "chat":
            return "synthesize"
        return "generate_hypotheses"

    def after_verify(state: AgentState) -> str | list[str]:
        if state["budget"].exhausted(deps.now()):
            return "finalize"
        if state.get("draft") is None:
            return "finalize"
        rounds = int(state.get("verification_rounds", 0))
        if (
            state.get("needs_more_evidence")
            and rounds <= deps.settings.critic_max_rounds
        ):
            return ["log_analyst", "code_analyst", "knowledge_analyst"]
        return "human_review"

    graph.add_conditional_edges(
        "plan",
        after_plan,
        ["log_analyst", "code_analyst", "knowledge_analyst", "finalize"],
    )
    graph.add_edge("log_analyst", "merge_evidence")
    graph.add_edge("code_analyst", "merge_evidence")
    graph.add_edge("knowledge_analyst", "merge_evidence")
    graph.add_conditional_edges(
        "merge_evidence",
        after_merge,
        ["synthesize", "generate_hypotheses", "finalize"],
    )
    graph.add_edge("synthesize", "finalize")
    graph.add_edge("generate_hypotheses", "verify_hypotheses")
    graph.add_conditional_edges(
        "verify_hypotheses",
        after_verify,
        [
            "log_analyst",
            "code_analyst",
            "knowledge_analyst",
            "human_review",
            "finalize",
        ],
    )
    graph.add_edge("human_review", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer)


__all__ = ["build_graph"]
