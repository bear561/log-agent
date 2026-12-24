# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/plan.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 规划节点：把用户问题转换为结构化调查计划
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit, parse_json_model, sources_overview
from logagent.graph.state import AgentState
from logagent.llm.base import ChatMessage, LLMError
from logagent.models.agent import InvestigationPlan, NodeError
from logagent.prompts import load_prompt


def _clamp_plan(plan: InvestigationPlan, deps: GraphDeps) -> InvestigationPlan:
    """把模型给出的时间窗、服务与关键词收敛到允许范围内。"""
    now = deps.now()
    max_window = timedelta(hours=deps.settings.max_query_hours)
    end = min(plan.end, now)
    start = max(plan.start, now - max_window)
    if start >= end:
        start = end - timedelta(hours=1)
    return plan.model_copy(
        update={
            "start": start,
            "end": end,
            "services": plan.services[:10],
            "keywords": plan.keywords[:8],
        }
    )


def _selected_services(state: AgentState) -> list[str]:
    """合并用户选中的多个服务与单服务字段，去重并保持顺序。"""
    alert = state.get("alert")
    services = [item for item in (state.get("services") or []) if item]
    single = state.get("service") or (
        alert.service if alert is not None else None
    )
    if single and single not in services:
        services.insert(0, single)
    return list(dict.fromkeys(services))


def _fallback_plan(state: AgentState, deps: GraphDeps) -> InvestigationPlan:
    """规划失败时退回最近 1 小时的默认时间窗计划。"""
    now = deps.now()
    return InvestigationPlan(
        objective=state.get("question", ""),
        start=now - timedelta(hours=1),
        end=now,
        services=_selected_services(state),
        keywords=[],
        notes="规划降级：使用默认时间窗",
    )


def make_plan_node(deps: GraphDeps):
    """创建规划节点（闭包绑定运行时依赖）。"""
    async def plan_node(state: AgentState) -> dict[str, Any]:
        """用 cheap 档模型生成结构化调查计划，解析失败重试一次后降级为默认计划。"""
        budget = state["budget"]
        if reason := budget.exhausted(deps.now()):
            budget.flag(reason)
            return {"budget": budget}

        now = deps.now()
        alert = state.get("alert")
        selected_services = _selected_services(state)
        service_hint = (
            selected_services[0] if len(selected_services) == 1 else None
        )
        # 获取上下文
        context: dict[str, Any] = {
            "question": state.get("question", ""),
            "service_hint": service_hint,
            "services_hint": selected_services,
            "since_hint": state.get("since"),
            "until_hint": state.get("until"),
            "now_utc": now.isoformat(),
            "max_window_hours": deps.settings.max_query_hours,
            "log_sources": sources_overview(deps.sources),
            "alert": (
                alert.model_dump(mode="json", exclude={"raw"})
                if alert is not None
                else None
            ),
        }
        # 拼接信息 加载对应的Plan.md文档
        messages = [
            ChatMessage(role="system", content=load_prompt("plan")),
            ChatMessage(role="user", content=json.dumps(context, ensure_ascii=False)),
        ]
        emit({"type": "progress", "node": "plan", "detail": "制定取证计划"})

        plan: InvestigationPlan | None = None
        errors: list[NodeError] = []
        # 尝试两次
        for attempt in range(2):
            try:
                response = await deps.router.complete(
                    "cheap", messages, max_tokens=4096, json_mode=True
                )
            except LLMError as exc:
                errors.append(NodeError(node="plan", message=str(exc), transient=exc.transient))
                budget.flag("llm_unavailable")
                break
            budget.record_usage(response.usage)
            try:
                plan = _clamp_plan(parse_json_model(InvestigationPlan, response.text), deps)
                break
            except (ValueError, TypeError) as exc:
                if attempt == 0:
                    messages.append(ChatMessage(role="assistant", content=response.text))
                    messages.append(
                        ChatMessage(
                            role="user",
                            content=f"输出无法解析为计划 JSON（{exc}）。请只输出符合要求的 JSON。",
                        )
                    )
                else:
                    errors.append(NodeError(node="plan", message=f"计划解析失败: {exc}"))
                    budget.flag("plan_degraded")
        #降级层一个小时的窗口
        if plan is None:
            plan = _fallback_plan(state, deps)
            budget.flag("plan_degraded")
        elif selected_services:
            merged = list(
                dict.fromkeys([*plan.services, *selected_services])
            )[:10]
            plan = plan.model_copy(update={"services": merged})

        emit(
            {
                "type": "plan",
                "objective": plan.objective,
                "start": plan.start.isoformat(),
                "end": plan.end.isoformat(),
                "services": plan.services,
                "keywords": plan.keywords,
            }
        )
        return {"plan": plan, "budget": budget, "errors": errors}

    return plan_node


__all__ = ["make_plan_node"]
