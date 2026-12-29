# -*- coding: utf-8 -*-
"""
@File    : src/logagent/tools/log_tools.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志工具集：搜索、聚合、字段与源列表，供 LLM 调用
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field

from logagent.llm.redact import redact
from logagent.llm.untrusted import wrap_untrusted
from logagent.models.incident import Evidence, EvidenceKind
from logagent.models.log import LogEvent, LogQuery
from logagent.sources.base import LogSource
from logagent.tools.base import Tool, ToolContext, ToolResult
from logagent.utils.excerpt import summarize_stack_trace
from logagent.utils.time import parse_time

UNTRUSTED_OPEN = "<untrusted_log_data>"
UNTRUSTED_CLOSE = "</untrusted_log_data>"


class LogSearchArgs(BaseModel):
    source: str | None = Field(
        default=None, description="日志源名称；缺省时按服务路由到所有可用源"
    )
    services: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    start: str = Field(description="ISO8601 UTC 或相对时间，如 2h")
    end: str = Field(default="now", description="ISO8601 UTC 或 now")
    limit: int = Field(default=20, ge=1, le=50)
    order: Literal["asc", "desc"] = "desc"


class LogAggregateArgs(BaseModel):
    source: str
    group_by: list[str] = Field(min_length=1, max_length=3)
    services: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    start: str
    end: str = "now"


class LogFieldsArgs(BaseModel):
    source: str
    service: str | None = None


def _build_query(
    args: LogSearchArgs | LogAggregateArgs, ctx: ToolContext, limit: int
) -> tuple[LogQuery, list[str]]:
    """由工具参数构建内部 LogQuery：解析时间、按上限收缩窗口并记录提示。"""
    notes: list[str] = []
    now = ctx.now()
    start = parse_time(args.start, now=now)
    end = parse_time(args.end, now=now, default=now)
    max_window = timedelta(hours=ctx.settings.max_query_hours)
    if end - start > max_window:
        start = end - max_window
        notes.append(f"时间窗已收缩到上限 {ctx.settings.max_query_hours} 小时")
    if start >= end:
        raise ValueError("start 必须早于 end")
    query = LogQuery(
        services=args.services,
        levels=args.levels,
        keywords=args.keywords,
        start=start,
        end=end,
        limit=limit,
        order=getattr(args, "order", "desc"),
    )
    return query, notes


def _event_excerpt(event: LogEvent) -> str:
    """把单条日志渲染为带时间/级别/服务/追踪 ID 的单行摘要并脱敏。"""
    parts = [
        event.ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        f"[{event.level or '-'}]",
        event.service or "-",
        event.message,
    ]
    if event.trace_id:
        parts.append(f"trace_id={event.trace_id}")
    return redact(" ".join(parts))


def _event_evidence(
    ctx: ToolContext, source: LogSource, event: LogEvent, query: LogQuery
) -> Evidence:
    """为一条日志事件创建可引用的 LOG 证据。"""
    return Evidence(
        id=ctx.new_evidence_id(),
        kind=EvidenceKind.LOG,
        source=source.name,
        locator=f"{source.name}:{event.id or event.ts.isoformat()}",
        excerpt=summarize_stack_trace(_event_excerpt(event), 2000),
        query=query.model_dump_json(),
    )


def _selected_services(
    ctx: ToolContext, service: str | None = None
) -> list[str]:
    """返回本次调查选中的服务列表（优先运行上下文，其次工具入参）。"""
    if ctx.services:
        return list(ctx.services)
    if ctx.service:
        return [ctx.service]
    if service:
        return [service]
    return []


def _allowed_sources(
    ctx: ToolContext, service: str | None = None
) -> list[LogSource]:
    """返回本次调查允许访问的日志源集合（按选中服务路由或全部源）。"""
    targets = _selected_services(ctx, service)
    if not targets:
        return ctx.registry.all()
    allowed: dict[str, LogSource] = {}
    for target in targets:
        for source in ctx.registry.resolve(target, tenant_id=ctx.tenant_id):
            allowed.setdefault(source.name, source)
    return list(allowed.values())


def _source_names(sources: list[LogSource]) -> dict[str, LogSource]:
    """把日志源列表按名称索引，便于范围校验时查找。"""
    return {source.name: source for source in sources}


def _resolve_named_source(
    ctx: ToolContext, name: str, service: str | None = None
) -> LogSource:
    """按名称解析日志源，并强制其处于当前服务允许的范围内。"""
    allowed = _source_names(_allowed_sources(ctx, service))
    if name in allowed:
        return allowed[name]
    targets = _selected_services(ctx, service)
    if targets:
        available = ", ".join(sorted(allowed)) or "<空>"
        raise ValueError(
            f"日志源 '{name}' 不在当前服务可用范围（可用: {available}）"
        )
    return ctx.registry.get(name)


def _resolve_sources(
    ctx: ToolContext, name: str | None, service: str | None
) -> list[LogSource]:
    """解析本次查询要访问的日志源：指定名称则校验范围，否则取全部允许源。"""
    if name:
        return [_resolve_named_source(ctx, name, service)]
    return _allowed_sources(ctx, service)


async def _search(args: LogSearchArgs, ctx: ToolContext) -> ToolResult:
    """跨允许源并发查询并合并结果，按时间排序截断后生成日志证据。"""
    limit = min(args.limit, ctx.settings.agent_search_limit)
    query, notes = _build_query(args, ctx, limit)
    sources = _resolve_sources(ctx, args.source, args.services[0] if args.services else None)

    collected: list[tuple[LogSource, LogEvent]] = []
    for source in sources:
        if not source.capabilities().search:
            notes.append(f"源 {source.name} 不支持 search，已跳过")
            continue
        try:
            events = await source.search(query)
        except Exception as exc:
            notes.append(f"源 {source.name} 查询失败: {exc}")
            continue
        collected.extend((source, event) for event in events)

    collected.sort(key=lambda pair: pair[1].ts, reverse=query.order == "desc")
    collected = collected[:limit]

    evidence = [
        _event_evidence(ctx, source, event, query) for source, event in collected
    ]
    lines = [f"{item.id} | {item.excerpt}" for item in evidence]
    header = f"命中 {len(evidence)} 条（limit={limit}）。"
    if notes:
        header += " 注意: " + "; ".join(notes)
    if not evidence:
        header += " 无匹配日志；可尝试放宽时间窗、去掉部分 keyword 或更换 level。"
    content = f"{header}\n" + wrap_untrusted(
        "\n".join(lines), "untrusted_log_data"
    )
    return ToolResult(content=content, evidence=evidence)


async def _aggregate(args: LogAggregateArgs, ctx: ToolContext) -> ToolResult:
    """在单个支持聚合的源上按字段分组计数，并输出前 50 组证据。"""
    query, notes = _build_query(args, ctx, ctx.settings.max_query_limit)
    source = _resolve_named_source(
        ctx,
        args.source,
        args.services[0] if args.services else None,
    )
    if not source.capabilities().aggregate:
        return ToolResult(
            ok=False,
            content=f"源 {source.name} 不支持聚合；请改用 log_search 后自行归纳。",
        )
    buckets = await source.aggregate(query, args.group_by)
    evidence: list[Evidence] = []
    lines: list[str] = []
    for bucket in buckets[:50]:
        item = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.LOG,
            source=source.name,
            locator=f"{source.name}:aggregate:{json.dumps(bucket.key, ensure_ascii=False)}",
            excerpt=redact(json.dumps({"key": bucket.key, "count": bucket.count},
                                      ensure_ascii=False)),
            query=query.model_dump_json(),
        )
        evidence.append(item)
        lines.append(f"{item.id} | {bucket.key} -> {bucket.count}")
    header = f"聚合完成，共 {len(buckets)} 组（展示前 {len(lines)} 组）。"
    if notes:
        header += " 注意: " + "; ".join(notes)
    content = f"{header}\n" + wrap_untrusted(
        "\n".join(lines), "untrusted_log_data"
    )
    return ToolResult(content=content, evidence=evidence)


async def _fields(args: LogFieldsArgs, ctx: ToolContext) -> ToolResult:
    """列出指定日志源可用字段及其类型。"""
    source = _resolve_named_source(ctx, args.source)
    fields = await source.fields(args.service)
    lines = [f"{field.name} ({field.type})" for field in fields]
    return ToolResult(content="可用字段:\n" + ("\n".join(lines) or "<无 schema 信息>"))


async def _list_sources(_: None, ctx: ToolContext) -> ToolResult:
    """返回允许访问的日志源及其能力摘要。"""
    lines: list[str] = []
    for source in _allowed_sources(ctx):
        caps = source.capabilities()
        lines.append(
            f"{source.name}: search={caps.search} aggregate={caps.aggregate} "
            f"schema={caps.field_schema} max_range_hours={caps.max_range_hours}"
        )
    return ToolResult(content="已配置日志源:\n" + ("\n".join(lines) or "<空>"))


def build_log_tools() -> list[Tool]:
    """构造日志工具集（源列表、检索、聚合、字段查询），全部只读。"""
    return [
        Tool(
            name="list_log_sources",
            description="列出已配置的日志源及其能力（search/aggregate/schema/时间窗上限）。",
            handler=_list_sources,
        ),
        Tool(
            name="log_search",
            description=(
                "按内部 DSL 检索日志：服务、级别、关键词（AND 语义）、时间窗。"
                "返回带证据 ID 的日志条目，供结论引用。只读。"
            ),
            handler=_search,
            args_model=LogSearchArgs,
        ),
        Tool(
            name="log_aggregate",
            description=(
                "对匹配日志按字段分组计数（如 service/level/host），用于看错误分布。"
                "仅支持声明 aggregate 能力的源。只读。"
            ),
            handler=_aggregate,
            args_model=LogAggregateArgs,
        ),
        Tool(
            name="log_fields",
            description="查看某个日志源的可用字段，帮助构造过滤条件。只读。",
            handler=_fields,
            args_model=LogFieldsArgs,
        ),
    ]


__all__ = ["LogAggregateArgs", "LogFieldsArgs", "LogSearchArgs", "build_log_tools"]
