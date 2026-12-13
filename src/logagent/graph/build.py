# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/build.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 构建 LangGraph 调查图：plan → log_analyst → synthesize → finalize
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes import (
    make_finalize_node,
    make_log_analyst_node,
    make_plan_node,
    make_synthesize_node,
)
from logagent.graph.state import AgentState
from logagent.llm.base import LLMError

# P1 拓扑（对话式排查）。P2 在 plan 前加入 triage/dedupe，
# P4 在 plan 与合并之间并行展开 code/change/knowledge 分析。
#
#   START -> plan -> log_analyst -> synthesize -> finalize -> END
#              \----------> finalize（预算耗尽 / 降级）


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
    graph.add_node("log_analyst", make_log_analyst_node(deps), retry_policy=_RETRY)
    graph.add_node("synthesize", make_synthesize_node(deps), retry_policy=_RETRY)
    graph.add_node("finalize", make_finalize_node(deps))

    graph.add_edge(START, "plan")

    def after_plan(state: AgentState) -> str:
        return "finalize" if state["budget"].exhausted(deps.now()) else "log_analyst"

    def after_analyst(state: AgentState) -> str:
        return "finalize" if state["budget"].exhausted(deps.now()) else "synthesize"

    graph.add_conditional_edges("plan", after_plan, ["log_analyst", "finalize"])
    graph.add_conditional_edges("log_analyst", after_analyst, ["synthesize", "finalize"])
    graph.add_edge("synthesize", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer)


__all__ = ["build_graph"]
