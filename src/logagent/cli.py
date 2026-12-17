# -*- coding: utf-8 -*-
"""
@File    : src/logagent/cli.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : Typer 命令行入口：启动服务、检索日志、列出日志源与发起聊天调查
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, timedelta

import typer
import uvicorn

from logagent import __version__
from logagent.config import get_settings
from logagent.models.log import LogEvent, LogQuery
from logagent.sources import FakeSource, FileSource, build_registry
from logagent.sources.base import LogSource
from logagent.utils.time import resolve_window, utcnow

app = typer.Typer(no_args_is_help=True, help="logagent 命令行")


def _select_source(
    name: str, path: str | None, settings
) -> LogSource:
    if name == "fake":
        return FakeSource()
    if name == "file":
        target = path or settings.file_source_path
        if not target:
            raise typer.BadParameter("file 源需要 --path 或 LOGAGENT_FILE_SOURCE_PATH")
        return FileSource(target)
    return build_registry(settings).get(name)


def _print_events(events: list[LogEvent]) -> None:
    if not events:
        typer.echo("没有匹配的日志")
        return
    typer.echo(f"{'TIME(UTC)':20} {'LEVEL':7} {'SERVICE':16} MESSAGE")
    typer.echo("-" * 100)
    for event in events:
        timestamp = event.ts.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
        message = (event.message or "").replace("\n", " ")[:120]
        typer.echo(
            f"{timestamp:20} {(event.level or '-'):7} {(event.service or '-'):16} {message}"
        )


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host"),
    port: int | None = typer.Option(None, "--port"),
    reload: bool = typer.Option(False, "--reload", help="开发模式自动重载"),
) -> None:
    """启动 HTTP API。"""
    settings = get_settings()
    uvicorn.run(
        "logagent.api.app:app",
        host=host or settings.api_host,
        port=port or settings.api_port,
        reload=reload,
    )


@app.command()
def search(
    source: str = typer.Option("fake", "--source", "-S", help="日志源名称"),
    path: str | None = typer.Option(None, "--path", help="file 源的文件路径"),
    since: str = typer.Option("1h", "--since", help="now / 30m / 2h / ISO8601"),
    until: str | None = typer.Option(None, "--until"),
    service: list[str] | None = typer.Option(None, "--service", "-s", help="可重复"),
    level: list[str] | None = typer.Option(None, "--level", "-l", help="可重复"),
    keyword: list[str] | None = typer.Option(None, "--keyword", "-k", help="可重复"),
    limit: int = typer.Option(20, "--limit", min=1, max=500),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查询日志（P0 支持 fake / file 源）。"""
    settings = get_settings()
    log_source = _select_source(source, path, settings)

    try:
        start, end = resolve_window(since, until, default_hours=1)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    capabilities = log_source.capabilities()
    if end - start > timedelta(hours=capabilities.max_range_hours):
        raise typer.BadParameter(
            f"时间窗超过该日志源上限 {capabilities.max_range_hours} 小时"
        )

    query = LogQuery(
        services=service or [],
        levels=level or [],
        keywords=keyword or [],
        start=start,
        end=end,
        limit=min(limit, settings.max_query_limit),
        order="desc",
    )
    events = asyncio.run(log_source.search(query))

    if as_json:
        typer.echo(
            json.dumps(
                [event.model_dump(mode="json") for event in events],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    _print_events(events)


@app.command()
def sources() -> None:
    """列出当前配置的日志源。"""
    settings = get_settings()
    registry = build_registry(settings)

    async def run() -> None:
        for log_source in registry.all():
            healthy = await log_source.health()
            capabilities = log_source.capabilities()
            typer.echo(
                f"{log_source.name:12} healthy={str(healthy):5} "
                f"search={capabilities.search} aggregate={capabilities.aggregate} "
                f"schema={capabilities.field_schema}"
            )

    asyncio.run(run())


@app.command()
def chat(
    question: str = typer.Argument(..., help="排查问题，如『payment-api 最近为什么超时』"),
    service: str | None = typer.Option(None, "--service", "-s"),
    since: str | None = typer.Option(None, "--since", help="时间窗提示: 30m / 2h / ISO8601"),
    until: str | None = typer.Option(None, "--until"),
    memory: bool = typer.Option(False, "--memory", help="用内存检查点（无需 Postgres）"),
    as_json: bool = typer.Option(False, "--json", help="输出最终结果 JSON"),
) -> None:
    """对话式日志排查（P1）：本地直接执行 LangGraph，流式打印取证进度。"""
    # 延迟导入，保证 `logagent --help` 快速返回。
    from uuid import uuid4

    from logagent.catalog.deploy_resolver import catalog_source_router
    from logagent.graph import (
        AgentState,
        BudgetState,
        GraphDeps,
        build_graph,
        final_state,
        iter_run_events,
        make_checkpointer,
    )
    from logagent.llm.router import ModelRouter
    from logagent.storage.db import session_scope
    from logagent.utils.aio import use_selector_event_loop

    use_selector_event_loop()
    settings = get_settings()
    if not (settings.llm_api_key and settings.llm_model):
        typer.echo(
            "LLM 未配置：请设置 LOGAGENT_LLM_API_KEY 与 LOGAGENT_LLM_MODEL"
            "（OpenAI 兼容端点还需 LOGAGENT_LLM_BASE_URL）",
            err=True,
        )
        raise typer.Exit(1)
    if memory:
        settings = settings.model_copy(update={"checkpointer": "memory"})

    async def run() -> None:
        router = ModelRouter(settings)
        deps = GraphDeps(
            router=router,
            sources=build_registry(
                settings, service_router=catalog_source_router(session_scope)
            ),
            settings=settings,
        )
        run_id = str(uuid4())
        state: AgentState = {
            "run_id": run_id,
            "tenant_id": settings.default_tenant,
            "mode": "chat",
            "question": question,
            "service": service,
            "since": since,
            "until": until,
            "evidence": [],
            "errors": [],
            "budget": BudgetState.from_settings(settings),
        }
        try:
            async with make_checkpointer(settings) as checkpointer:
                graph = build_graph(deps, checkpointer)
                async for event in iter_run_events(graph, state, run_id):
                    if not as_json:
                        _print_progress(event)
                snapshot = await final_state(graph, run_id)
                answer = snapshot.values.get("answer")
                evidence = snapshot.values.get("evidence", [])
                budget = snapshot.values.get("budget")
        finally:
            await router.aclose()

        if answer is None:
            typer.echo("执行结束但没有产出结论", err=True)
            raise typer.Exit(1)
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "answer": answer.model_dump(mode="json"),
                        "evidence": [item.model_dump(mode="json") for item in evidence],
                        "degraded_flags": budget.degraded_flags if budget else [],
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
            return
        typer.echo("\n" + "=" * 80)
        typer.echo(answer.answer)
        typer.echo(f"\n置信度: {answer.confidence.value}   引用: {answer.evidence_ids}")
        if answer.follow_ups:
            typer.echo("建议后续动作:")
            for item in answer.follow_ups:
                typer.echo(f"  - {item}")
        if budget and budget.degraded_flags:
            typer.echo(f"降级标记: {budget.degraded_flags}")

    asyncio.run(run())


def _print_progress(event: dict) -> None:
    kind = event.get("type")
    if kind == "progress":
        typer.echo(f"[{event.get('node')}] {event.get('detail')}")
    elif kind == "plan":
        typer.echo(
            f"[plan] {event.get('objective')} "
            f"({event.get('start')} ~ {event.get('end')})"
        )
    elif kind == "tool_call":
        args = json.dumps(event.get("arguments", {}), ensure_ascii=False)
        typer.echo(f"  -> {event.get('tool')} {args[:200]}")
    elif kind == "tool_result":
        typer.echo(
            f"  <- {event.get('tool')} ok={event.get('ok')} "
            f"evidence={event.get('evidence_count')}"
        )


@app.command()
def version() -> None:
    """显示版本。"""
    typer.echo(f"logagent {__version__} ({utcnow().isoformat()})")


if __name__ == "__main__":
    app()
