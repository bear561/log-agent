# -*- coding: utf-8 -*-
"""
@File    : src/logagent/scanners/service.py
@Time    : 2026-12-24
@Author  : Xiong Jie
@Desc    : 日志异常扫描服务：按服务目录遍历日志源，命中规则后走告警入库闭环
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from logagent.catalog.deploy_resolver import catalog_source_router
from logagent.catalog.models import ServiceEntry
from logagent.config import Settings
from logagent.incidents.fingerprint import compute_fingerprint
from logagent.incidents.ingest import AlertIngestService
from logagent.incidents.normalize import normalize_alerts
from logagent.llm.redact import redact
from logagent.models.alert import IncidentStatus
from logagent.models.log import LogEvent, LogQuery
from logagent.notifications.service import NotificationService, notification_job_id
from logagent.scanners.models import ScanFinding, ScanReport, ScanRule
from logagent.sources import build_registry
from logagent.sources.base import LogSource
from logagent.sources.configs import aclose_source
from logagent.sources.registry import SourceRegistry
from logagent.storage.db import session_scope as default_session_scope
from logagent.storage.models import Incident, LogSourceConfig, Service
from logagent.utils.excerpt import summarize_stack_trace, truncate_middle
from logagent.utils.time import ensure_utc, utcnow

SessionScopeFactory = Callable[[], AbstractContextManager[Session]]
EnqueueFn = Callable[[str, tuple[Any, ...], str | None], Awaitable[None]]
RegistryFactory = Callable[[str], SourceRegistry]

_SAMPLE_LIMIT = 3
_SAMPLE_CHARS = 300


def _active_services(
    session_scope: SessionScopeFactory, tenant_id: str | None
) -> dict[str, list[str]]:
    """读取启用中的服务目录条目，按租户分组返回服务名。"""
    with session_scope() as session:
        query = session.query(Service).filter(Service.is_active.is_(True))
        if tenant_id:
            query = query.filter(Service.tenant_id == tenant_id)
        rows = query.order_by(Service.tenant_id, Service.name).all()
        grouped: dict[str, list[str]] = defaultdict(list)
        for row in rows:
            try:
                entry = ServiceEntry.model_validate(row.entry)
            except ValidationError:
                continue
            grouped[row.tenant_id].append(entry.service)
        return dict(grouped)


def _build_registry(
    settings: Settings,
    tenant_id: str,
    session_scope: SessionScopeFactory,
    registry_factory: RegistryFactory | None,
) -> SourceRegistry:
    """构建指定租户的日志源注册表（环境变量 + 数据库配置）。"""
    if registry_factory is not None:
        return registry_factory(tenant_id)
    with session_scope() as session:
        rows = (
            session.query(LogSourceConfig)
            .filter(
                LogSourceConfig.tenant_id == tenant_id,
                LogSourceConfig.enabled.is_(True),
            )
            .order_by(LogSourceConfig.name)
            .all()
        )
        return build_registry(
            settings,
            service_router=catalog_source_router(session_scope),
            tenant_id=tenant_id,
            source_configs=rows,
        )


def _select_sources(
    registry: SourceRegistry, tenant_id: str, service: str, rule: ScanRule
) -> list[LogSource]:
    """按服务目录路由与规则 source 白名单筛选本次查询的日志源。"""
    allowed = registry.resolve(service, tenant_id=tenant_id)
    if rule.log_sources:
        names = set(rule.log_sources)
        allowed = [source for source in allowed if source.name in names]
    else:
        # 默认跳过内置 fake 演示源，避免合成日志产生噪声事故；需要时可在规则中显式指定。
        allowed = [source for source in allowed if source.name != "fake"]
    return [source for source in allowed if source.capabilities().search]


def _sample_line(event: LogEvent) -> str:
    """把一条日志渲染成脱敏后的告警注解示例片段（保留堆栈关键帧）。"""
    timestamp = event.ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    level = event.level or "-"
    summary = summarize_stack_trace(redact(event.message or ""), _SAMPLE_CHARS)
    message = summary.replace("\n", " | ")
    return f"{timestamp} [{level}] {message}"


def _stack_annotations(
    collected: list[tuple[LogSource, LogEvent]],
) -> tuple[str | None, str | None]:
    """从命中事件中提取异常首行与堆栈摘要，供并行代码分析员解析调用栈。"""
    for _source, event in collected:
        message = event.message or ""
        if "\n" not in message:
            continue
        summary = summarize_stack_trace(redact(message), 1500)
        lines = [line.strip() for line in summary.splitlines() if line.strip()]
        if not lines or "\n" not in summary:
            continue
        headline = next(
            (
                line
                for line in lines
                if "Exception" in line or "Error" in line
            ),
            lines[0],
        )
        return truncate_middle(headline, 300), summary
    return None, None


def _build_alert_payload(
    rule: ScanRule,
    service: str,
    *,
    start: datetime,
    end: datetime,
    collected: list[tuple[LogSource, LogEvent]],
) -> dict[str, Any]:
    """把规则命中转换为 generic 兼容的 scanner 告警负载。"""
    sources = sorted({source.name for source, _ in collected})
    samples = [
        f"{source.name}: {_sample_line(event)}"
        for source, event in collected[:_SAMPLE_LIMIT]
    ]
    summary = (
        f"日志扫描规则 {rule.name} 在服务 {service} 窗口内"
        f"命中 {len(collected)} 条异常日志"
    )
    description = (
        f"时间窗 {start.isoformat()} ~ {end.isoformat()}；"
        f"命中源: {', '.join(sources) or '-'}；阈值: {rule.threshold}；"
        f"示例: {' | '.join(samples) or '-'}"
    )
    annotations: dict[str, str] = {
        "summary": summary,
        "description": description,
    }
    exception_head, stack_trace = _stack_annotations(collected)
    if exception_head:
        annotations["exception"] = exception_head
    if stack_trace:
        annotations["stack_trace"] = stack_trace
    return {
        "alerts": [
            {
                "name": f"LogScan:{rule.name}",
                "service": service,
                "severity": rule.severity,
                "status": "firing",
                "starts_at": start.isoformat(),
                "labels": {
                    "origin": "log_scan",
                    "rule": rule.name,
                    "service": service,
                    "severity": rule.severity,
                },
                "annotations": annotations,
            }
        ]
    }


def _has_active_incident(
    session: Session,
    tenant_id: str,
    fingerprint: str,
    *,
    now: datetime,
    dedupe_window_minutes: int,
) -> bool:
    """判断同一指纹在去重窗口内是否已有未关闭事故，避免周期扫描重复建单。

    超过去重窗口的旧事故（即使未关闭）不再阻塞新的异常事故，
    与 AlertIngestService 的去重语义保持一致。
    """
    rows = (
        session.query(Incident)
        .filter(
            Incident.tenant_id == tenant_id,
            Incident.fingerprint == fingerprint,
            Incident.status != IncidentStatus.CLOSED.value,
        )
        .all()
    )
    window = timedelta(minutes=dedupe_window_minutes)
    return any(
        now - ensure_utc(row.last_seen_at) <= window
        for row in rows
        if row.last_seen_at is not None
    )


async def scan_anomalies(
    settings: Settings,
    *,
    now: datetime | None = None,
    tenant_id: str | None = None,
    rules: list[ScanRule] | None = None,
    enqueue: EnqueueFn | None = None,
    session_scope: SessionScopeFactory = default_session_scope,
    registry_factory: RegistryFactory | None = None,
) -> ScanReport:
    """执行一次日志异常扫描：命中规则的日志转为告警事故并触发通知/分析。"""
    from logagent.scanners.rules import default_scan_rules

    current = now or utcnow()
    active_rules = rules or default_scan_rules()
    report = ScanReport()
    services_by_tenant = _active_services(session_scope, tenant_id)
    report.scanned_tenants = len(services_by_tenant)

    for tenant, services in services_by_tenant.items():
        registry = _build_registry(
            settings, tenant, session_scope, registry_factory
        )
        try:
            for service in services:
                report.scanned_services += 1
                for rule in active_rules:
                    if rule.services and service not in rule.services:
                        continue
                    window_minutes = (
                        rule.window_minutes
                        or settings.scan_lookback_minutes
                    )
                    start = current - timedelta(minutes=window_minutes)
                    end = current
                    sources = _select_sources(
                        registry, tenant, service, rule
                    )
                    if not sources:
                        continue
                    limit = min(
                        max(rule.threshold, 3), settings.max_query_limit
                    )
                    query = LogQuery(
                        services=[service],
                        levels=rule.levels,
                        keywords=rule.keywords,
                        start=start,
                        end=end,
                        limit=limit,
                        order="desc",
                    )
                    collected: list[tuple[LogSource, LogEvent]] = []
                    for source in sources:
                        try:
                            events = await source.search(query)
                        except Exception as exc:
                            report.errors.append(
                                f"{tenant}/{service}/{source.name}: "
                                f"查询失败 {type(exc).__name__}"
                            )
                            continue
                        collected.extend(
                            (source, event) for event in events
                        )
                    if len(collected) < rule.threshold:
                        continue

                    payload = _build_alert_payload(
                        rule,
                        service,
                        start=start,
                        end=end,
                        collected=collected,
                    )
                    alert = normalize_alerts(
                        "scanner",
                        payload,
                        now=current,
                        max_alerts=1,
                    )[0]
                    fingerprint = compute_fingerprint(tenant, alert)
                    with session_scope() as db:
                        if _has_active_incident(
                            db,
                            tenant,
                            fingerprint,
                            now=current,
                            dedupe_window_minutes=(
                                settings.alert_dedupe_window_minutes
                            ),
                        ):
                            report.skipped_active += 1
                            continue
                        ingest = AlertIngestService(
                            settings,
                            NotificationService(
                                settings.notification_channels,
                                now=lambda: current,
                            ),
                        )
                        result = ingest.ingest(
                            db,
                            tenant_id=tenant,
                            provider="scanner",
                            payload=payload,
                            actor="scanner",
                        )

                    for outcome in result.results:
                        source_names = sorted(
                            {source.name for source, _ in collected}
                        )
                        report.findings.append(
                            ScanFinding(
                                tenant_id=tenant,
                                service=service,
                                rule=rule.name,
                                sources=source_names,
                                matched=len(collected),
                                threshold=rule.threshold,
                                window_start=start,
                                window_end=end,
                                incident_id=outcome.incident_id,
                                decision=outcome.decision.value,
                            )
                        )
                    await _dispatch_jobs(
                        settings,
                        tenant_id=tenant,
                        result=result,
                        enqueue=enqueue,
                        errors=report.errors,
                    )
        finally:
            for source in registry.all():
                await aclose_source(source)
    return report


async def _dispatch_jobs(
    settings: Settings,
    *,
    tenant_id: str,
    result: Any,
    enqueue: EnqueueFn | None,
    errors: list[str],
) -> None:
    """入队通知投递与自动分析任务；入队失败记入扫描错误不中断扫描。"""
    if enqueue is None:
        return
    for delivery_id in result.delivery_ids:
        try:
            await enqueue(
                "deliver_notification",
                (delivery_id,),
                notification_job_id(delivery_id, 0),
            )
        except Exception as exc:
            errors.append(
                f"{tenant_id}: 通知入队失败 {type(exc).__name__}"
            )
    if not (settings.llm_api_key and settings.llm_model):
        return
    for outcome in result.results:
        if outcome.decision.value != "created":
            continue
        try:
            await enqueue(
                "analyze_incident",
                (tenant_id, outcome.incident_id),
                f"analyze:{outcome.incident_id}",
            )
        except Exception as exc:
            errors.append(
                f"{tenant_id}: 分析入队失败 {type(exc).__name__}"
            )


__all__ = ["scan_anomalies"]
