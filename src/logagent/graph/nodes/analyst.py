# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/analyst.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 取证分析员公共 ReAct 循环：工具调用、预算守卫、事件与证据收集
"""

from __future__ import annotations

import json
from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.llm.base import ChatMessage, LLMError
from logagent.models.agent import NodeError
from logagent.models.incident import Evidence
from logagent.prompts import load_prompt
from logagent.tools.base import ToolContext, ToolRegistry

_CODE_STOP_REASONS = frozenset(
    {
        "code_not_configured",
        "no_catalog_deploys",
        "no_service_repos",
        "no_deploy_commit",
    }
)


def _remaining_tool_calls(state: AgentState) -> int:
    """计算当前状态剩余可用的工具调用额度。"""
    budget = state["budget"]
    return budget.max_tool_calls - budget.tool_calls_used


async def run_react_analyst(
    *,
    deps: GraphDeps,
    state: AgentState,
    node_name: str,
    prompt_name: str,
    tools: ToolRegistry,
    ctx: ToolContext,
    start_detail: str,
    context: dict[str, Any],
) -> dict[str, Any]:
    """通用 ReAct 取证循环：调用模型→执行工具→回填结果，带预算、去重与熔断保护。"""
    budget = state["budget"]
    if reason := budget.exhausted(deps.now()):
        budget.flag(reason)
        emit(
            {
                "type": "progress",
                "node": node_name,
                "detail": "预算已耗尽，跳过取证",
            }
        )
        return {"pending_evidence": [], "errors": []}

    if "remaining_tool_calls" not in context:
        context["remaining_tool_calls"] = _remaining_tool_calls(state)
    messages = [
        ChatMessage(role="system", content=load_prompt(prompt_name)),
        ChatMessage(role="user", content=json.dumps(context, ensure_ascii=False)),
    ]
    collected: list[Evidence] = []
    errors: list[NodeError] = []
    executed_calls: dict[str, str] = {}
    empty_knowledge_results = 0
    node_tool_calls = 0
    tool_call_cap = max(1, int(deps.settings.analyst_max_tool_calls))
    emit({"type": "progress", "node": node_name, "detail": start_detail})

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
                NodeError(
                    node=node_name,
                    message=str(exc),
                    transient=exc.transient,
                )
            )
            budget.flag("llm_unavailable")
            break
        budget.record_usage(response.usage)

        if not response.tool_calls:
            break

        messages.append(
            ChatMessage(
                role="assistant",
                content=response.text,
                tool_calls=response.tool_calls,
            )
        )
        stopped = False
        for call in response.tool_calls:
            if reason := budget.exhausted(deps.now()):
                budget.flag(reason)
                stopped = True
                break
            call_key = (
                f"{call.name}:"
                + json.dumps(
                    call.arguments,
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                )
            )
            cached = executed_calls.get(call_key)
            if cached is None and node_tool_calls >= tool_call_cap:
                stopped = True
                break
            emit(
                {
                    "type": "tool_call",
                    "node": node_name,
                    "tool": call.name,
                    "arguments": call.arguments,
                    "step": _step + 1,
                }
            )
            if cached is not None:
                emit(
                    {
                        "type": "tool_result",
                        "node": node_name,
                        "tool": call.name,
                        "ok": True,
                        "evidence_count": 0,
                        "degraded": False,
                        "reason": None,
                        "cached": True,
                    }
                )
                messages.append(
                    ChatMessage(
                        role="tool",
                        tool_call_id=call.id,
                        content=(
                            "（重复调用已跳过，沿用上次结果）\n"
                            + cached
                        ),
                    )
                )
                continue
            node_tool_calls += 1
            budget.record_tool_calls()
            result = await tools.execute(call.name, call.arguments, ctx)
            executed_calls[call_key] = result.content
            collected.extend(result.evidence)
            if result.degraded and result.reason:
                if node_name == "code_analyst":
                    budget.flag("code_degraded")
                    if result.reason == "version_mismatch":
                        budget.flag("version_mismatch")
            emit(
                {
                    "type": "tool_result",
                    "node": node_name,
                    "tool": call.name,
                    "ok": result.ok,
                    "evidence_count": len(result.evidence),
                    "degraded": result.degraded,
                    "reason": result.reason,
                }
            )
            messages.append(
                ChatMessage(
                    role="tool",
                    tool_call_id=call.id,
                    content=result.content,
                )
            )
            if (
                node_name == "code_analyst"
                and result.degraded
                and result.reason in _CODE_STOP_REASONS
            ):
                stopped = True
                break
            if node_name == "knowledge_analyst":
                if (
                    result.ok
                    and not result.degraded
                    and not result.evidence
                ):
                    empty_knowledge_results += 1
                    if empty_knowledge_results >= 2:
                        stopped = True
                        break
                elif result.evidence:
                    empty_knowledge_results = 0
        if stopped:
            break
    else:
        budget.flag("step_limit")

    emit(
        {
            "type": "progress",
            "node": node_name,
            "detail": f"取证完成，共 {len(collected)} 条证据",
        }
    )
    return {"pending_evidence": collected, "errors": errors}


__all__ = ["run_react_analyst"]
