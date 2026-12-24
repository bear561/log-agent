# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/knowledge_analyst.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : 知识分析节点：用 runbook/case memory 工具做历史经验取证
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.analyst import run_react_analyst
from logagent.graph.nodes.common import analyst_shared_context, emit
from logagent.graph.state import AgentState
from logagent.tools.base import ToolContext


def make_knowledge_analyst_node(deps: GraphDeps):
    """创建知识取证节点（闭包绑定运行时依赖）。"""
    async def knowledge_analyst_node(
        state: AgentState,
    ) -> dict[str, Any]:
        """知识取证入口：未配置知识服务时直接跳过，不调用 LLM。"""
        if deps.knowledge is None:
            emit(
                {
                    "type": "progress",
                    "node": "knowledge_analyst",
                    "detail": "知识检索未配置，跳过知识取证",
                }
            )
            return {"pending_evidence": [], "errors": []}

        plan = state.get("plan")
        alert = state.get("alert")
        service = state.get("service")
        services = list(state.get("services") or [])
        if service and service not in services:
            services.insert(0, service)
        context: dict[str, Any] = {
            "question": state.get("question", ""),
            "service": service,
            "services": services,
            "plan": plan.model_dump(mode="json") if plan else None,
            "alert": (
                alert.model_dump(mode="json", exclude={"raw"})
                if alert is not None
                else None
            ),
        }
        context.update(analyst_shared_context(state))
        ctx = ToolContext(
            tenant_id=state.get("tenant_id", ""),
            registry=deps.sources,
            settings=deps.settings,
            now=deps.now,
            knowledge=deps.knowledge,
            evidence_prefix="knowledge",
        )
        return await run_react_analyst(
            deps=deps,
            state=state,
            node_name="knowledge_analyst",
            prompt_name="knowledge_analyst",
            tools=deps.knowledge_tool_registry(),
            ctx=ctx,
            start_detail="开始知识/历史案例取证",
            context=context,
        )

    return knowledge_analyst_node


__all__ = ["make_knowledge_analyst_node"]
