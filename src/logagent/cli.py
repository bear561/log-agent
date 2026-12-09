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
def version() -> None:
    """显示版本。"""
    typer.echo(f"logagent {__version__} ({utcnow().isoformat()})")


if __name__ == "__main__":
    app()