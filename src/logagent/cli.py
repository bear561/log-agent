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
from pathlib import Path

import typer
import uvicorn

from logagent import __version__
from logagent.catalog.loader import CatalogLoadError
from logagent.catalog.sync import CatalogSyncService
from logagent.config import get_settings
from logagent.knowledge.services import build_knowledge_services
from logagent.llm.redact import redact
from logagent.models.log import LogEvent, LogQuery
from logagent.repos.indexer.pipeline import RepoIndexer
from logagent.repos.services import build_code_services
from logagent.sources import FakeSource, FileSource, build_registry
from logagent.sources.base import LogSource
from logagent.sources.registry import SourceRegistry
from logagent.storage.db import session_scope
from logagent.storage.models import Repo
from logagent.tools.base import ToolContext, ToolRegistry
from logagent.tools.code_tools import build_code_tools
from logagent.utils.time import resolve_window, utcnow

app = typer.Typer(no_args_is_help=True, help="logagent 命令行")
catalog_app = typer.Typer(no_args_is_help=True, help="服务目录管理")
app.add_typer(catalog_app, name="catalog")


def _select_source(
    name: str, path: str | None, settings
) -> LogSource:
    """按名称选择日志源：支持 fake/file 快捷方式及配置构建的远程源。"""
    if name == "fake":
        return FakeSource()
    if name == "file":
        target = path or settings.file_source_path
        if not target:
            raise typer.BadParameter("file 源需要 --path 或 LOGAGENT_FILE_SOURCE_PATH")
        return FileSource(target)
    return build_registry(
        settings, tenant_id=settings.default_tenant
    ).get(name)


def _print_events(events: list[LogEvent]) -> None:
    """以对齐表格输出日志事件摘要。"""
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
        timeout_graceful_shutdown=settings.api_graceful_shutdown_seconds,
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
    """查询日志（支持 fake、file 及已配置的远程日志源）。"""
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
    registry = build_registry(settings, tenant_id=settings.default_tenant)

    async def run() -> None:
        """遍历已配置日志源并打印健康状态与能力。"""
        for log_source in registry.all():
            healthy = await log_source.health()
            capabilities = log_source.capabilities()
            typer.echo(
                f"{log_source.name:12} healthy={str(healthy):5} "
                f"search={capabilities.search} aggregate={capabilities.aggregate} "
                f"schema={capabilities.field_schema}"
            )

    asyncio.run(run())


@app.command("scan")
def scan_logs(
    tenant: str | None = typer.Option(
        None, "--tenant", help="租户 ID（默认扫描所有启用服务的租户）"
    ),
    rules: str | None = typer.Option(
        None, "--rules", help="扫描规则 YAML 路径"
    ),
    enqueue: bool = typer.Option(
        True, "--enqueue/--no-enqueue", help="是否入队通知与分析任务"
    ),
    as_json: bool = typer.Option(False, "--json", help="输出扫描报告 JSON"),
) -> None:
    """同步执行一次异常日志扫描，命中规则时创建事故并触发报告。"""
    from logagent.api.queue import close_arq_pool, enqueue_job
    from logagent.scanners import ScanRuleError, load_scan_rules, scan_anomalies

    settings = get_settings()
    try:
        loaded = load_scan_rules(rules or settings.scan_rules_path)
    except ScanRuleError as exc:
        typer.echo(f"规则加载失败: {exc}", err=True)
        raise typer.Exit(1) from exc

    async def run():
        async def _enqueue(function, args, job_id):
            await enqueue_job(function, *args, job_id=job_id)

        try:
            return await scan_anomalies(
                settings,
                tenant_id=tenant,
                rules=loaded,
                enqueue=_enqueue if enqueue else None,
            )
        finally:
            if enqueue:
                await close_arq_pool()

    try:
        report = asyncio.run(run())
    except Exception as exc:
        typer.echo(f"扫描失败: {redact(str(exc))[:500]}", err=True)
        raise typer.Exit(1) from exc

    if as_json:
        typer.echo(report.model_dump_json(indent=2))
        return
    typer.echo(
        f"scan tenants={report.scanned_tenants} "
        f"services={report.scanned_services} "
        f"findings={len(report.findings)} "
        f"skipped_active={report.skipped_active} "
        f"errors={len(report.errors)}"
    )
    for item in report.findings:
        typer.echo(
            f"  - {item.tenant_id}/{item.service} rule={item.rule} "
            f"matched={item.matched} threshold={item.threshold} "
            f"incident={item.incident_id} decision={item.decision}"
        )
    for error in report.errors:
        typer.echo(f"WARN {error}", err=True)


@app.command()
def chat(
    question: str = typer.Argument(..., help="排查问题，如『payment-api 最近为什么超时』"),
    service: str | None = typer.Option(None, "--service", "-s"),
    since: str | None = typer.Option(None, "--since", help="时间窗提示: 30m / 2h / ISO8601"),
    until: str | None = typer.Option(None, "--until"),
    memory: bool = typer.Option(False, "--memory", help="用内存检查点（无需 Postgres）"),
    as_json: bool = typer.Option(False, "--json", help="输出最终结果 JSON"),
) -> None:
    """对话式日志排查：本地直接执行 LangGraph，流式打印取证进度。"""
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
        """组装依赖并执行一次 chat 模式调查，按输出模式打印结果。"""
        router = ModelRouter(settings)
        deps = GraphDeps(
            router=router,
            sources=build_registry(
                settings,
                service_router=catalog_source_router(session_scope),
                tenant_id=settings.default_tenant,
            ),
            settings=settings,
            code=build_code_services(
                settings, session_scope_factory=session_scope
            ),
            knowledge=build_knowledge_services(
                settings, session_scope_factory=session_scope
            ),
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
    """把图事件渲染为终端进度行（进度、计划、工具调用与结果）。"""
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


@app.command("eval")
def eval_gate(
    dataset: str | None = typer.Option(
        None, "--dataset", help="golden 数据集 JSON 路径"
    ),
    as_json: bool = typer.Option(False, "--json", help="输出完整报告 JSON"),
) -> None:
    """运行离线评测门禁（检索/引用/groundedness/故障/注入）。"""
    from logagent.eval.runner import run_evaluation

    report = run_evaluation(dataset_path=dataset)
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        metrics = report.metrics
        typer.echo(
            f"cases: retrieval={metrics.retrieval_cases} "
            f"incidents={metrics.incident_cases} "
            f"faults={metrics.fault_cases}"
        )
        for gate in report.gates:
            status = "PASS" if gate.passed else "FAIL"
            typer.echo(
                f"{status} {gate.name}={gate.value} "
                f"threshold={gate.threshold}"
            )
        typer.echo(
            f"eval {'PASS' if report.passed else 'FAIL'} "
            f"duration_ms={report.duration_ms:.1f}"
        )
    if not report.passed:
        raise typer.Exit(1)


@catalog_app.command("sync")
def catalog_sync(
    tenant: str | None = typer.Option(
        None, "--tenant", help="租户 ID（默认 LOGAGENT_DEFAULT_TENANT）"
    ),
    catalog_dir: str | None = typer.Option(
        None, "--catalog-dir", help="服务目录根目录"
    ),
) -> None:
    """从 YAML 目录同步服务目录（按租户子目录）。"""
    settings = get_settings()
    effective_tenant = tenant or settings.default_tenant
    target = catalog_dir or settings.catalog_dir
    try:
        with session_scope() as session:
            report = CatalogSyncService(target).sync(
                session, tenant_id=effective_tenant
            )
    except CatalogLoadError as exc:
        typer.echo("服务目录校验失败:", err=True)
        for error in exc.errors:
            typer.echo(f"  - {error}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"catalog synced tenant={effective_tenant} "
        f"created={report.created} updated={report.updated} "
        f"deactivated={report.deactivated} "
        f"repos_upserted={report.repos_upserted}"
    )


@app.command("index-repo")
def index_repo(
    repo: str = typer.Argument(..., help="仓库名称或 ID"),
    commit: str = typer.Argument(..., help="commit sha（7-40 位）"),
    tenant: str | None = typer.Option(None, "--tenant"),
) -> None:
    """同步执行指定仓库 commit 的代码索引。"""
    settings = get_settings()
    effective_tenant = tenant or settings.default_tenant
    try:
        with session_scope() as session:
            repo_row = (
                session.query(Repo)
                .filter(
                    Repo.tenant_id == effective_tenant,
                    (Repo.id == repo) | (Repo.name == repo),
                )
                .first()
            )
            if repo_row is None:
                typer.echo(
                    f"仓库不存在: {repo}（tenant={effective_tenant}）",
                    err=True,
                )
                raise typer.Exit(1)
            row = RepoIndexer(settings).index(
                session,
                tenant_id=effective_tenant,
                repo_id=repo_row.id,
                commit=commit,
            )
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"索引失败: {redact(str(exc))[:500]}", err=True)
        raise typer.Exit(1) from exc
    indexed_at = (
        row.indexed_at.isoformat() if row.indexed_at is not None else "-"
    )
    typer.echo(
        f"commit={row.commit} status={row.status} "
        f"symbols={row.symbol_count} chunks={row.chunk_count} "
        f"embedded={row.embedded_count} "
        f"truncated={row.truncated_files} indexed_at={indexed_at}"
    )


@app.command("resolve-stack")
def resolve_stack(
    file: Path = typer.Argument(..., help="包含堆栈文本的文件"),
    service: str = typer.Argument(..., help="服务名"),
    tenant: str | None = typer.Option(None, "--tenant"),
    env: str = typer.Option("prod", "--env"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """解析堆栈并定位部署 commit 上的代码（调试/冒烟用）。"""
    try:
        raw = file.read_bytes()
    except OSError as exc:
        typer.echo(f"读取文件失败: {exc}", err=True)
        raise typer.Exit(1) from exc
    if len(raw) > 100_000:
        typer.echo("堆栈文件超过 100KB 上限", err=True)
        raise typer.Exit(1)
    text = raw.decode("utf-8", errors="replace")
    settings = get_settings()
    effective_tenant = tenant or settings.default_tenant
    code_services = build_code_services(
        settings, session_scope_factory=session_scope
    )
    ctx = ToolContext(
        tenant_id=effective_tenant,
        registry=SourceRegistry(),
        settings=settings,
        code=code_services,
    )
    result = asyncio.run(
        ToolRegistry(build_code_tools()).execute(
            "resolve_stacktrace",
            {"stacktrace": text, "service": service, "env": env},
            ctx,
        )
    )
    if as_json:
        payload = {
            "ok": result.ok,
            "degraded": result.degraded,
            "reason": result.reason,
            "content": result.content,
            "evidence": [
                item.model_dump(mode="json") for item in result.evidence
            ],
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    typer.echo(
        f"ok={result.ok} degraded={result.degraded} "
        f"reason={result.reason or '-'}"
    )
    typer.echo(result.content)
    if result.evidence:
        typer.echo("证据:")
        for item in result.evidence:
            typer.echo(
                f"  - {item.id} | {item.locator} | {item.excerpt[:120]}"
            )


if __name__ == "__main__":
    app()
