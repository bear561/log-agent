# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/code_analyst.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 代码分析节点：用只读代码工具做部署 commit 上的代码定位与变更取证
"""

from __future__ import annotations

from typing import Any

from logagent.catalog.deploy_resolver import get_service_entry
from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.analyst import run_react_analyst
from logagent.graph.nodes.common import analyst_shared_context, emit
from logagent.graph.state import AgentState
from logagent.tools.base import ToolContext


def _service_mapping_missing(
    deps: GraphDeps, tenant_id: str, service: str
) -> bool:
    """服务目录已有条目但缺少仓库或部署映射时返回 True。

    无服务目录条目时保持原行为（由代码工具降级并标记 code_degraded）。
    """
    if deps.code is None:
        return False
    try:
        with deps.code.session_scope() as session:
            entry = get_service_entry(
                session, tenant_id=tenant_id, service=service
            )
    except Exception:
        return False
    return bool(
        entry is not None and (not entry.repos or not entry.deploys)
    )


def make_code_analyst_node(deps: GraphDeps):
    """创建代码取证节点（闭包绑定运行时依赖）。"""
    async def code_analyst_node(state: AgentState) -> dict[str, Any]:
        """代码取证入口：未配置代码情报或服务缺少仓库/部署映射时直接跳过。"""
        if deps.code is None:
            emit(
                {
                    "type": "progress",
                    "node": "code_analyst",
                    "detail": "代码情报未配置，跳过代码取证",
                }
            )
            return {"pending_evidence": [], "errors": []}
        service = state.get("service")
        services = list(state.get("services") or [])
        if service and service not in services:
            services.insert(0, service)
        if services and all(
            _service_mapping_missing(deps, state.get("tenant_id", ""), item)
            for item in services
        ):
            emit(
                {
                    "type": "progress",
                    "node": "code_analyst",
                    "detail": "服务未配置仓库/部署映射，跳过代码取证",
                }
            )
            return {"pending_evidence": [], "errors": []}

        plan = state.get("plan")
        alert = state.get("alert")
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
