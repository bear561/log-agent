# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/log_analyst.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 日志分析节点：驱动工具调用循环并收集证据
"""

from __future__ import annotations

import json
from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit, sources_overview
from logagent.graph.state import AgentState
from logagent.llm.base import ChatMessage, LLMError
from logagent.models.agent import NodeError
from logagent.models.incident import Evidence
from logagent.prompts import load_prompt
from logagent.tools.base import ToolContext


def make_log_analyst_node(deps: GraphDeps):
    async def log_analyst_node(state: AgentState) -> dict[str, Any]:
        budget = state["budget"]
        if reason := budget.exhausted(deps.now()):
            budget.flag(reason)
            return {"budget": budget}

        tools = deps.tool_registry()
        ctx = ToolContext(
            tenant_id=state.get("tenant_id", ""),
            registry=deps.sources,
            settings=deps.settings,
            now=deps.now,
        )
        plan = state.get("plan")
        context = {
            "question": state.get("question", ""),
            "plan": plan.model_dump(mode="json") if plan else None,
            "log_sources": sources_overview(deps.sources),
            "remaining_tool_calls": budget.max_tool_calls - budget.tool_calls_used,
        }
        messages = [
            ChatMessage(role="system", content=load_prompt("log_analyst")),
            ChatMessage(role="user", content=json.dumps(context, ensure_ascii=False)),
        ]
        collected: list[Evidence] = []
        errors: list[NodeError] = []
        emit({"type": "progress", "node": "log_analyst", "detail": "开始日志取证"})

        # 多轮工具调用取证，直到模型不再请求工具或预算/步数耗尽
        for _step in range(deps.settings.analyst_max_steps):
            if reason := budget.exhausted(deps.now()):
                budget.flag(reason)
                break
            try:
                response = await deps.router.complete(
                    "strong", messages, tools=tools.specs(), max_tokens=8192
                )
            except LLMError as exc:
                errors.append(
                    NodeError(node="log_analyst", message=str(exc), transient=exc.transient)
                )
                budget.flag("llm_unavailable")
                break
            budget.record_usage(response.usage)

            if not response.tool_calls:
                break

            messages.append(
                ChatMessage(
                    role="assistant", content=response.text, tool_calls=response.tool_calls
                )
            )
            stopped = False
            for call in response.tool_calls:
                if reason := budget.exhausted(deps.now()):
                    budget.flag(reason)
                    stopped = True
                    break
                budget.record_tool_calls()
                emit(
                    {
                        "type": "tool_call",
                        "tool": call.name,
                        "arguments": call.arguments,
                        "step": _step + 1,
                    }
                )
                result = await tools.execute(call.name, call.arguments, ctx)
                collected.extend(result.evidence)
                emit(
                    {
                        "type": "tool_result",
                        "tool": call.name,
                        "ok": result.ok,
                        "evidence_count": len(result.evidence),
                    }
                )
                messages.append(
                    ChatMessage(role="tool", tool_call_id=call.id, content=result.content)
                )
            if stopped:
                break
        else:
            budget.flag("step_limit")

        emit(
            {
                "type": "progress",
                "node": "log_analyst",
                "detail": f"取证完成，共 {len(collected)} 条证据",
            }
        )
        return {"evidence": collected, "budget": budget, "errors": errors}

    return log_analyst_node


__all__ = ["make_log_analyst_node"]
