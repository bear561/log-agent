# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/analysis.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 告警事故分析 worker 任务：执行代码感知根因图、保存报告并支持人工确认恢复
"""

from __future__ import annotations

from typing import Any, cast

import structlog
from langgraph.types import Command

from logagent.catalog.deploy_resolver import catalog_source_router
from logagent.config import Settings, get_settings
from logagent.graph import (
    AgentState,
    BudgetState,
    GraphDeps,
    build_graph,
    final_state,
    iter_run_events,
    make_checkpointer,
    resolve_graph_input,
    run_config,
)
from logagent.graph.nodes.finalize import build_incident_report
from logagent.incidents.analysis import (
    build_alert_state,
    save_incident_report,
)
from logagent.incidents.lifecycle import transition_incident
from logagent.knowledge.services import build_knowledge_services
from logagent.llm.router import ModelRouter
from logagent.models.alert import IncidentStatus
from logagent.observability.audit import record_audit
from logagent.repos.services import build_code_services
from logagent.sources import build_registry
from logagent.storage.db import session_scope
from logagent.storage.models import Incident
from logagent.utils.time import utcnow

logger = structlog.get_logger(__name__)


def _router_model(router: ModelRouter) -> str | None:
    """尽力读取 strong 档模型名写入报告，异常时降级为 None。"""
    try:
        return router.model_for("strong") or None
    except Exception:
        return None


def _mark_analyzing(tenant_id: str, incident_id: str) -> Any | None:
    """把事故推进到 analyzing 并记审计；不存在/已关闭时返回 None。"""
    with session_scope() as session:
        incident = (
            session.query(Incident)
            .filter(
                Incident.id == incident_id,
                Incident.tenant_id == tenant_id,
            )
            .first()
        )
        if incident is None:
            return None
        status = IncidentStatus(incident.status)
        if status is IncidentStatus.CLOSED:
            return None
        if status is not IncidentStatus.ANALYZING:
            transition_incident(incident, IncidentStatus.ANALYZING, now=utcnow())
            record_audit(
                session,
                tenant_id=tenant_id,
                actor="worker",
                action="incident.analyzing_started",
                resource_type="incident",
                resource_id=incident.id,
                detail={"from": status.value, "to": "analyzing"},
            )
            session.commit()
        return incident


async def _delete_thread(checkpointer: Any, thread_id: str) -> None:
    """删除指定 thread 的旧检查点，供手动重新分析时重新取证。"""
    import inspect

    deleter = getattr(checkpointer, "adelete_thread", None)
    if callable(deleter):
        result = deleter(thread_id)
        if inspect.isawaitable(result):
            await result
        return
    sync_deleter = getattr(checkpointer, "delete_thread", None)
    if callable(sync_deleter):
        sync_deleter(thread_id)


async def _execute_graph(
    settings: Settings,
    *,
    router: ModelRouter,
    thread_id: str,
    tenant_id: str,
    state: Any | None = None,
    resume: dict[str, Any] | None = None,
    fresh: bool = False,
) -> Any | None:
    """按初始状态或人工确认 Command 执行图；返回最终状态快照。"""
    deps = GraphDeps(
        router=router,
        sources=build_registry(
            settings,
            service_router=catalog_source_router(session_scope),
            tenant_id=tenant_id,
        ),
        settings=settings,
        code=build_code_services(
            settings, session_scope_factory=session_scope
        ),
        knowledge=build_knowledge_services(
            settings, session_scope_factory=session_scope
        ),
    )
    async with make_checkpointer(settings) as checkpointer:
        if fresh:
            # 新的分析任务（含手动重跑）必须清理旧 thread 状态，
            # 否则带 reducer 的 pending_evidence 会把旧证据合并进新报告。
            await _delete_thread(checkpointer, thread_id)
        graph = build_graph(deps, checkpointer)
        if resume is not None:
            current = await graph.aget_state(run_config(thread_id))
            if not current.interrupts:
                return None
            graph_input: Any = Command(resume=resume)
            should_execute = True
        elif fresh:
            graph_input = state
            should_execute = True
        else:
            # 任务重试：待执行节点从检查点续跑；检查点已跑完则复用最终状态，
            # 不重跑（避免重复消耗 token 与上一轮证据残留）。
            plan = await resolve_graph_input(graph, thread_id, state)
            graph_input = plan.graph_input
            should_execute = plan.should_execute
        if should_execute:
            async for _event in iter_run_events(graph, graph_input, thread_id):
                pass
        return await final_state(graph, thread_id)


def _persist_snapshot(
    tenant_id: str,
    incident_id: str,
    snapshot: Any,
    *,
    router: ModelRouter,
) -> None:
    """把图快照中的报告（或中断/降级时的确定性报告）落库并推进事故状态。"""
    values = snapshot.values or {}
    interrupted = bool(getattr(snapshot, "interrupts", ()))
    report = values.get("report")
    if interrupted or report is None:
        report = build_incident_report(
            cast(AgentState, values), model=_router_model(router)
        )
        if interrupted:
            report = report.model_copy(update={"needs_human": True})
        transition = not interrupted
    else:
        transition = True
    with session_scope() as session:
        incident = (
            session.query(Incident)
            .filter(
                Incident.id == incident_id,
                Incident.tenant_id == tenant_id,
            )
            .first()
        )
        if incident is None:
            return
        if IncidentStatus(incident.status) is IncidentStatus.CLOSED:
            logger.warning(
                "incident.analysis.closed_skipped", incident_id=incident_id
            )
            return
        save_incident_report(
            session,
            incident,
            report,
            transition_to_analyzed=transition,
        )


async def analyze_incident(
    ctx: dict[str, Any], tenant_id: str, incident_id: str
) -> None:
    """Arq 任务：执行告警事故的代码感知根因分析并持久化报告。"""
    settings = get_settings()
    incident = _mark_analyzing(tenant_id, incident_id)
    if incident is None:
        logger.info(
            "incident.analysis.skipped",
            incident_id=incident_id,
            tenant_id=tenant_id,
        )
        return
    state = build_alert_state(
        incident, budget=BudgetState.from_settings(settings)
    )
    router = ModelRouter(settings)
    thread_id = f"incident:{incident_id}"
    try:
        snapshot = await _execute_graph(
            settings,
            router=router,
            thread_id=thread_id,
            tenant_id=tenant_id,
            state=state,
            fresh=int(ctx.get("job_try", 1) or 1) <= 1,
        )
        if snapshot is None:
            return
        _persist_snapshot(
            tenant_id, incident_id, snapshot, router=router
        )
    finally:
        await router.aclose()


async def resume_incident_review(
    ctx: dict[str, Any],
    tenant_id: str,
    incident_id: str,
    decision: str,
    comment: str = "",
) -> None:
    """Arq 任务：人工确认后恢复被 interrupt 的告警分析线程并完成报告。"""
    if decision not in ("approved", "rejected"):
        raise ValueError("invalid review decision")
    settings = get_settings()
    with session_scope() as session:
        incident = (
            session.query(Incident)
            .filter(
                Incident.id == incident_id,
                Incident.tenant_id == tenant_id,
            )
            .first()
        )
        if incident is None or IncidentStatus(
            incident.status
        ) is not IncidentStatus.ANALYZING:
            logger.warning(
                "incident.review.skipped",
                incident_id=incident_id,
                tenant_id=tenant_id,
            )
            return
    router = ModelRouter(settings)
    thread_id = f"incident:{incident_id}"
    try:
        snapshot = await _execute_graph(
            settings,
            router=router,
            thread_id=thread_id,
            tenant_id=tenant_id,
            resume={"decision": decision, "comment": comment},
        )
        if snapshot is None:
            logger.warning(
                "incident.review.no_pending_interrupt",
                incident_id=incident_id,
            )
            return
        if getattr(snapshot, "interrupts", ()):
            logger.warning(
                "incident.review.still_interrupted",
                incident_id=incident_id,
            )
            return
        _persist_snapshot(
            tenant_id, incident_id, snapshot, router=router
        )
    finally:
        await router.aclose()


__all__ = ["analyze_incident", "resume_incident_review"]
