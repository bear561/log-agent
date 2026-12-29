# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/main.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : arq worker 入口：执行聊天调查并持久化结果
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import redis.asyncio as aioredis
import structlog
from arq import cron
from arq.connections import RedisSettings

from logagent.catalog.deploy_resolver import catalog_source_router
from logagent.config import get_settings
from logagent.graph import (
    BudgetState,
    GraphDeps,
    build_graph,
    final_state,
    iter_run_events,
    make_checkpointer,
    resolve_graph_input,
)
from logagent.graph.state import AgentState
from logagent.im.bot import reply_to_im_if_requested
from logagent.knowledge.services import build_knowledge_services
from logagent.llm.router import ModelRouter
from logagent.observability.metrics import ANALYSIS_RUNS, BUDGET_EXCEEDED
from logagent.prompts import PROMPT_VERSION
from logagent.repos.services import build_code_services
from logagent.sources import build_registry
from logagent.storage.db import session_scope
from logagent.storage.models import AgentRun
from logagent.utils.aio import use_selector_event_loop
from logagent.utils.time import utcnow
from logagent.worker.analysis import (
    analyze_incident,
    resume_incident_review,
)
from logagent.worker.events import RedisEventSink
from logagent.worker.indexing import index_repo_commit
from logagent.worker.notifications import (
    deliver_notification,
    retry_pending_notifications,
)
from logagent.worker.scanner import scan_anomaly_logs

# 必须在 arq 创建事件循环前执行（Windows 上的 psycopg 异步）。
use_selector_event_loop()

logger = structlog.get_logger(__name__)


def _load_run(run_id: str) -> dict[str, Any] | None:
    """读取 AgentRun 的租户、状态与输入，不存在返回 None。"""
    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        return {
            "tenant_id": run.tenant_id,
            "status": run.status,
            "input": run.input or {},
        }


def _mark_running(run_id: str) -> None:
    """把运行记录标记为 running 并写入开始时间。"""
    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        if run is not None:
            run.status = "running"
            run.started_at = utcnow()


def _persist_result(
    run_id: str,
    *,
    status: str,
    output: dict | None,
    tokens_in: int,
    tokens_out: int,
    error: str | None,
    evidence: list[dict] | None = None,
) -> None:
    """持久化运行结果：状态、答案、证据、token 统计、模型与结束时间。"""
    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return
        run.status = status
        run.output = output
        run.evidence = evidence
        run.tokens_in = tokens_in
        run.tokens_out = tokens_out
        run.error = error
        run.model = get_settings().llm_model
        run.prompt_version = PROMPT_VERSION
        run.finished_at = utcnow()


def _input_state(run_id: str, run: dict[str, Any]) -> AgentState:
    """把运行的输入负载转换为 chat 模式初始图状态。"""
    payload = run["input"]
    service = payload.get("service")
    services = [item for item in (payload.get("services") or []) if item]
    if service and service not in services:
        services.insert(0, service)
    if not service and len(services) == 1:
        service = services[0]
    return {
        "run_id": run_id,
        "tenant_id": run["tenant_id"],
        "mode": "chat",
        "question": payload.get("question", ""),
        "service": service,
        "services": services,
        "since": payload.get("since"),
        "until": payload.get("until"),
        "evidence": [],
        "errors": [],
        "budget": BudgetState.from_settings(get_settings()),
    }


async def run_chat(ctx: dict[str, Any], run_id: str) -> None:
    """Arq 任务：执行对话式排查，并支持检查点恢复。

    thread_id == run_id，任务重试时会从最后一个 Postgres 检查点继续，
    而不是重跑已完成的节点。
    """
    settings = get_settings()
    run = await asyncio.to_thread(_load_run, run_id)
    if run is None or run["status"] == "succeeded":
        return
    await asyncio.to_thread(_mark_running, run_id)

    sink = RedisEventSink(
        aioredis.from_url(settings.redis_url), run_id, settings.run_event_ttl_seconds
    )
    router = ModelRouter(settings)
    deps = GraphDeps(
        router=router,
        sources=build_registry(
            settings,
            service_router=catalog_source_router(session_scope),
            tenant_id=run["tenant_id"],
        ),
        settings=settings,
        code=build_code_services(
            settings, session_scope_factory=session_scope
        ),
        knowledge=build_knowledge_services(
            settings, session_scope_factory=session_scope
        ),
    )

    status = "failed"
    error: str | None = None
    output: dict | None = None
    evidence_output: list[dict] | None = None
    tokens_in = 0
    tokens_out = 0
    try:
        async with make_checkpointer(settings) as checkpointer:
            graph = build_graph(deps, checkpointer)
            # 重试语义：待执行节点用 None 输入从检查点续跑；检查点已跑完（结果未落库）
            # 则直接复用最终状态，不重跑；无检查点才从 START 全新执行。
            plan = await resolve_graph_input(
                graph, run_id, _input_state(run_id, run)
            )
            if plan.should_execute:
                async for event in iter_run_events(
                    graph, plan.graph_input, run_id
                ):
                    await sink.publish(event)
            snapshot = await final_state(graph, run_id)
            values = snapshot.values
            answer = values.get("answer")
            budget = values.get("budget")
            tokens_in = budget.tokens_in if budget else 0
            tokens_out = budget.tokens_out if budget else 0
            raw_evidence = values.get("evidence") or []
            evidence_output = [
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else dict(item)
                for item in raw_evidence
            ]
            if answer is not None:
                output = answer.model_dump(mode="json")
                status = "succeeded"
                if budget and budget.degraded_flags:
                    BUDGET_EXCEEDED.labels(run["tenant_id"]).inc()
            else:
                error = "图执行结束但没有产出结论"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        await sink.publish({"type": "error", "message": error})
        raise
    finally:
        await asyncio.to_thread(
            _persist_result,
            run_id,
            status=status,
            output=output,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            error=error,
            evidence=evidence_output,
        )
        ANALYSIS_RUNS.labels("chat", status).inc()
        job_try = ctx.get("job_try", 1)
        if status == "succeeded" or job_try >= ctx.get("max_tries", 3):
            await sink.publish({"type": "done", "status": status})
        try:
            await reply_to_im_if_requested(
                settings,
                run.get("input") or {},
                run_id,
                output=output,
                error=error,
                status=status,
            )
        except Exception as exc:
            logger.warning(
                "im.reply_unexpected_error",
                run_id=run_id,
                error_type=type(exc).__name__,
            )
        await sink.aclose()
        await router.aclose()


async def _on_worker_startup(ctx: dict[str, Any]) -> None:
    """worker 启动时输出进程与并发配置日志。"""
    settings = get_settings()
    logger.info(
        "worker.startup",
        pid=os.getpid(),
        max_jobs=settings.worker_max_jobs,
        job_completion_wait=settings.worker_job_completion_wait_seconds,
    )


async def _on_worker_shutdown(ctx: dict[str, Any]) -> None:
    logger.info("worker.shutdown_complete", pid=os.getpid())


class WorkerSettings:
    """Arq 入口：``uv run arq logagent.worker.main.WorkerSettings``。"""

    functions = [
        run_chat,
        deliver_notification,
        index_repo_commit,
        analyze_incident,
        resume_incident_review,
    ]
    cron_jobs = [
        cron(retry_pending_notifications, second=0),
        cron(scan_anomaly_logs, second=30),
    ]
    job_timeout = get_settings().worker_job_timeout_seconds
    max_tries = 3
    keep_result = 3600
    max_jobs = get_settings().worker_max_jobs
    job_completion_wait = (
        get_settings().worker_job_completion_wait_seconds
    )
    on_startup = _on_worker_startup
    on_shutdown = _on_worker_shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)


__all__ = ["WorkerSettings", "run_chat"]
