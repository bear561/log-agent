# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/code_analyst.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 代码分析节点：用只读代码工具做部署 commit 上的代码定位与变更取证
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.analyst import run_react_analyst
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.tools.base import ToolContext


def make_code_analyst_node(deps: GraphDeps):
    async def code_analyst_node(state: AgentState) -> dict[str, Any]:
        if deps.code is None:
            emit(
                {
                    "type": "progress",
                    "node": "code_analyst",
                    "detail": "代码情报未配置，跳过代码取证",
                }
            )
            return {"pending_evidence": [], "errors": []}

        plan = state.get("plan")
        alert = state.get("alert")
        context: dict[str, Any] = {
            "question": state.get("question", ""),
            "service": state.get("service"),
            "plan": plan.model_dump(mode="json") if plan else None,
            "alert": (
                alert.model_dump(mode="json", exclude={"raw"})
                if alert is not None
                else None
            ),
            "verification_hints": state.get("verification_hints") or [],
        }
        draft = state.get("draft")
        if draft is not None:
            context["previous_hypotheses"] = [
                {
                    "id": item.id,
                    "title": item.title,
                    "mechanism": item.mechanism,
                    "evidence_ids": item.evidence_ids,
                }
                for item in draft.hypotheses
            ]
        ctx = ToolContext(
            tenant_id=state.get("tenant_id", ""),
            registry=deps.sources,
            settings=deps.settings,
            now=deps.now,
            code=deps.code,
            evidence_prefix="code",
        )
        return await run_react_analyst(
            deps=deps,
            state=state,
            node_name="code_analyst",
            prompt_name="code_analyst",
            tools=deps.code_tool_registry(),
            ctx=ctx,
            start_detail="开始代码取证",
            context=context,
        )

    return code_analyst_node


__all__ = ["make_code_analyst_node"]
