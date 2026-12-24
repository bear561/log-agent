# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/log_analyst.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 日志分析节点：驱动只读日志工具调用循环并收集证据
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.analyst import run_react_analyst
from logagent.graph.nodes.common import analyst_shared_context, sources_overview
from logagent.graph.state import AgentState
from logagent.tools.base import ToolContext


def make_log_analyst_node(deps: GraphDeps):
    """创建日志取证节点（闭包绑定运行时依赖）。"""
    async def log_analyst_node(state: AgentState) -> dict[str, Any]:
        """日志取证入口：组装问题、计划、告警与共享证据上下文后进入 ReAct 循环。"""
        # 从上下文中获取Plan
        plan = state.get("plan")
        service = state.get("service")
        services = list(state.get("services") or [])
        if service and service not in services:
            services.insert(0, service)
        context: dict[str, Any] = {
            "question": state.get("question", ""),
            "service": service,
            "services": services,
            "plan": plan.model_dump(mode="json") if plan else None,
            "log_sources": sources_overview(deps.sources),
        }
        # 看看是否是alert
        alert = state.get("alert")
        if alert is not None:
            context["alert"] = alert.model_dump(
                mode="json", exclude={"raw"}
            )
        # 这里没太明白，大概是更新上下文
        context.update(analyst_shared_context(state))
        ctx = ToolContext(
            tenant_id=state.get("tenant_id", ""),
            registry=deps.sources,
            settings=deps.settings,
            now=deps.now,
            service=service,
            services=services,
        )
        return await run_react_analyst(
            deps=deps,
            state=state,
            node_name="log_analyst",
            prompt_name="log_analyst",
            tools=deps.tool_registry(),
            ctx=ctx,
            start_detail="开始日志取证",
            context=context,
        )

    return log_analyst_node


__all__ = ["make_log_analyst_node"]
